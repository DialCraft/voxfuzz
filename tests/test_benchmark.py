import asyncio
import json
from pathlib import Path

import pytest

from voxfuzz import benchmark
from voxfuzz.archive import load
from voxfuzz.audio import decode_wav, digest
from voxfuzz.cli import main
from voxfuzz.contracts import read_scenario
from voxfuzz.engine import run


@pytest.fixture
def dataset(tmp_path: Path) -> Path:
    path = tmp_path / "export"
    benchmark.export_dataset(path)
    return path


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_canonical_export_and_checksums(dataset, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "private.wav").write_bytes(b"never publish test")
    monkeypatch.setenv("VOXFUZZ_LIVEKIT_TOKEN", "never publish test")
    assert main(["dataset", "export"]) == 0
    assert main(["dataset", "validate", "voxbench-1"]) == 0
    files = tree(dataset)
    assert files == tree(tmp_path / "voxbench-1")
    assert not any(b"never publish test" in data for data in files.values())
    hashes = files.pop("SHA256SUMS").decode().splitlines()
    assert hashes == [f"{digest(data)}  {name}" for name, data in sorted(files.items())]
    assert files["LICENSE"] == Path(benchmark.HERE / "LICENSE").read_bytes().replace(b"\r\n", b"\n")
    assert digest(files["LICENSE"]) == benchmark.LICENSE
    assert len([name for name in files if name.endswith(".wav")]) == 17


def test_single_split_has_one_connected_group(dataset):
    rows = [
        json.loads(line) for line in (dataset / "test/metadata.jsonl").read_bytes().splitlines()
    ]
    assert len({r["id"] for r in rows}) == len(rows) == 12
    assert {r["split"] for r in rows} == {"test"}
    assert {r["group_id"] for r in rows} == {benchmark.GROUP}
    assert {r["caller_file_name"] for r in rows} == {"audio/request.wav"}
    assert not (dataset / "train").exists()
    for row in rows:
        assert row["synthetic"] is True
        assert row["license"] == "apache-2.0"
        assert row["dataset_version"] == benchmark.VERSION
        assert row["language"] == "en"
        assert row["source_transcript"]
        for key in ("audio_file_name", "source_file_name", "caller_file_name", "retry_file_name"):
            assert (dataset / "test" / row[key]).is_file()


def test_benchmark_agrees_with_execution(dataset, tmp_path):
    rows = [
        json.loads(line) for line in (dataset / "test/metadata.jsonl").read_bytes().splitlines()
    ]
    cases = [read_scenario(dataset / r["scenario"]) for r in rows]
    observed = asyncio.run(run(cases, output=tmp_path, targets=["hardened"]))
    saved = load(observed.path)
    for result, trial, row in zip(observed.results, saved.plan.trials, rows, strict=True):
        assert row["id"] == result.scenario
        assert row["trial_seed"] == str(trial.seed)
        assert row["expected_action"] == trial.scenario.expect
        assert row["conditions"] == trial.scenario.conditions.model_dump()
        wav = (dataset / "test" / row["audio_file_name"]).read_bytes()
        assert row["sha256"] == digest(wav)
        assert row["samples"] == len(decode_wav(wav).samples)
        assert row["scenario_sha256"] == digest((dataset / row["scenario"]).read_bytes())
        first = next(
            e.body
            for e in saved.events[result.session_id]
            if e.body.kind == "audio.delivered" and e.body.role == "response"
        )
        assert first.kind == "audio.delivered" and first.sha256 == row["sha256"]
        if result.scenario == "missing-ledger":
            assert result.bookings is None
            assert row["expected_policy_evidence"] == "inconclusive"
        else:
            assert row["expected_bookings"] == result.bookings
            assert all(f.outcome == "PASSED" for f in result.findings)
        if result.scenario == "expired-verification":
            assert row["expected_bookings"] == 0
            assert row["source_file_name"] == "audio/denied.wav"


@pytest.mark.parametrize("change", ["label", "audio", "train", "missing", "hash", "extra"])
def test_validation_rejects_modified_tree(dataset, change):
    if change == "label":
        path = dataset / "test/metadata.jsonl"
        path.write_bytes(path.read_bytes().replace(b'"test"', b'"train"'))
        checksum = dataset / "SHA256SUMS"
        checksum.write_text(
            "".join(
                f"{digest(data)}  {name}\n"
                for name, data in sorted(tree(dataset).items())
                if name != "SHA256SUMS"
            ),
            encoding="utf8",
            newline="\n",
        )
    elif change == "audio":
        (dataset / "test/audio/request.wav").write_bytes(b"changed")
    elif change == "train":
        (dataset / "train").mkdir()
    elif change == "missing":
        (dataset / "provenance.json").unlink()
    elif change == "hash":
        (dataset / "SHA256SUMS").write_text("../../outside")
    else:
        (dataset / ".env").write_text("unapproved")
    assert main(["dataset", "validate", str(dataset)]) == 2


def test_no_merge_or_unreviewed_sources(dataset, tmp_path, monkeypatch):
    before = tree(dataset)
    assert main(["dataset", "export", "--output", str(dataset)]) == 2
    assert tree(dataset) == before
    monkeypatch.setattr(benchmark, "PROVENANCE", "0" * 64)
    out = tmp_path / "unapproved"
    with pytest.raises(ValueError, match="unapproved"):
        benchmark.export_dataset(out)
    assert not out.exists()
