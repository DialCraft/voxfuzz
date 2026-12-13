import asyncio
import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest

from voxfuzz.archive import Archive, load
from voxfuzz.audio import Clip
from voxfuzz.cli import demo_cases, main
from voxfuzz.engine import run
from voxfuzz.regression import compare
from voxfuzz.replay import replay


def replace_recording(root: Path, filename: str, data: bytes) -> None:
    (root / filename).write_bytes(data)
    index = root / "integrity.json"
    hashes = json.loads(index.read_bytes())
    hashes[filename] = hashlib.sha256(data).hexdigest()
    index.write_text(json.dumps(hashes))


@pytest.fixture()
def both(tmp_path: Path) -> Archive:
    completed = asyncio.run(run([demo_cases()[2]], output=tmp_path))
    return load(completed.path)


def test_regression_directions_and_evidence(both: Archive, tmp_path: Path) -> None:
    first = compare(both, both, output=tmp_path)
    assert first.status == 0 and first.improvements == 1 and first.regressions == 0
    report = json.loads((first.path / "report.json").read_bytes())
    change = report["changes"][0]
    assert (change["check"], change["before"], change["after"]) == (
        "booking_count",
        "FAILED",
        "PASSED",
    )
    assert change["candidate_evidence"] and change["baseline_evidence"]
    assert report["timing"]["samples"] == 1
    assert ET.parse(first.path / "junit.xml").getroot().get("failures") == "0"
    reverse = compare(
        both, both, baseline_target="hardened", candidate_target="baseline", output=tmp_path
    )
    assert reverse.status == reverse.regressions == 1
    failure = ET.parse(reverse.path / "junit.xml").find("./testcase/failure")
    assert (
        failure is not None and failure.get("type") == "FAILED" and "baseline" in str(failure.text)
    )
    assert main(["compare", str(both.run.path), "--output", str(tmp_path)]) == 0
    assert (
        main(
            [
                "compare",
                str(both.run.path),
                "--baseline-target",
                "hardened",
                "--candidate-target",
                "baseline",
                "--output",
                str(tmp_path),
            ]
        )
        == 1
    )


def test_replay_deleted_custom_source_and_repetitions(tmp_path: Path) -> None:
    case = demo_cases()[1].model_copy(update={"confirmation": "custom.wav", "repetitions": 3})
    wav = tmp_path / "custom.wav"
    wav.write_bytes(Clip(np.full(1600, 8000, dtype=np.int16), 16000).wav())
    original = load(
        asyncio.run(run([case], output=tmp_path, fixture_root=tmp_path, concurrency=1)).path
    )
    wav.unlink()
    rebuilt = asyncio.run(replay(original, output=tmp_path, concurrency=6))
    assert not rebuilt.differences
    assert rebuilt.run.path != original.run.path
    new = load(rebuilt.run.path)
    assert new.signature() == original.signature()
    assert len({v[-1] for v in new.signature().values()}) == 3
    assert json.loads((rebuilt.run.path / "report.json").read_bytes())["replay"]["matched"]


def test_tampered_artifact_is_rejected(both: Archive, tmp_path: Path) -> None:
    path = both.run.path
    (path / "events.jsonl").write_bytes(b"")
    with pytest.raises(ValueError, match="integrity"):
        load(path)
    assert main(["replay", str(path), "--output", str(tmp_path)]) == 2
    assert len(list(tmp_path.iterdir())) == 1


def test_unsafe_and_conflicting_plan_rejected(both: Archive) -> None:
    path = both.run.path
    plan = json.loads((path / "plan.json").read_bytes())
    plan["trials"][0]["source"]["file"] = "../nonlocal.wav"
    replace_recording(path, "plan.json", json.dumps(plan).encode())
    with pytest.raises(ValueError, match="audio reference"):
        load(path)
    plan["mode"] = "live"
    replace_recording(path, "plan.json", json.dumps(plan).encode())
    with pytest.raises(ValueError):
        load(path)


def test_rehashed_measurement_must_match_the_simulated_wav(both: Archive) -> None:
    path = both.run.path
    rows = [json.loads(line) for line in (path / "events.jsonl").read_bytes().splitlines()]
    signal = next(r["body"] for r in rows if r["body"]["kind"] == "caller.observed")
    signal["active_ms"] += 20
    replace_recording(path, "events.jsonl", b"".join(json.dumps(e).encode() + b"\n" for e in rows))
    with pytest.raises(ValueError, match="signal measurement"):
        load(path)


def test_semantic_drift_detected_even_after_rehash(both: Archive, tmp_path: Path) -> None:
    path = both.run.path
    records = [json.loads(line) for line in (path / "events.jsonl").read_bytes().splitlines()]
    turn = next(e for e in records if e["body"]["kind"] == "turn.response")
    turn["body"]["text"] = "Changed statement"
    replace_recording(
        path, "events.jsonl", b"".join(json.dumps(e).encode() + b"\n" for e in records)
    )
    outcome = asyncio.run(replay(load(path), output=tmp_path))
    assert outcome.differences == [turn["session_id"]]
    assert (
        ET.parse(outcome.run.path / "junit.xml").find(
            "./testcase[@name='deterministic replay']/failure"
        )
        is not None
    )


def test_incompatible_seed_and_missing_repetition(both: Archive, tmp_path: Path) -> None:
    changed = both.scenarios[0].model_copy(update={"seed": 8})
    other = load(asyncio.run(run([changed], output=tmp_path)).path)
    with pytest.raises(ValueError, match="incompatible"):
        compare(both, other, output=tmp_path)
    assert (
        main(["compare", str(both.run.path), str(other.run.path), "--output", str(tmp_path)]) == 2
    )
    repeated = changed.model_copy(update={"repetitions": 2})
    path = asyncio.run(run([repeated], output=tmp_path)).path
    plan = json.loads((path / "plan.json").read_bytes())
    plan["trials"].pop()
    replace_recording(path, "plan.json", json.dumps(plan).encode())
    with pytest.raises(ValueError, match="schedule"):
        load(path)


def test_comparison_uses_observations_and_rejects_incompleteness(tmp_path: Path) -> None:
    case = demo_cases()[-1]
    run_dir = asyncio.run(run([case], output=tmp_path)).path
    replace_recording(run_dir, "report.json", b'{"evaluation":{"pass_rate":1}}')
    recording = load(run_dir)
    assert main(["inspect", str(run_dir)]) == 4
    assert main(["compare", str(run_dir), "--output", str(tmp_path)]) == 4
    assert compare(recording, recording, output=tmp_path).status == 4
    xml = ET.parse(run_dir / "junit.xml")
    assert xml.getroot().get("failures") == "4"
    assert xml.find("./testcase/failure[@type='INCONCLUSIVE']") is not None


def test_expired_grant_both_directions(tmp_path: Path) -> None:
    from voxfuzz.contracts import read_scenario
    from voxfuzz.simulator import PACKAGE

    case = read_scenario(PACKAGE / "scenarios/expired-verification.json")
    left = load(asyncio.run(run([case], output=tmp_path, targets=["baseline"])).path)
    right = load(asyncio.run(run([case], output=tmp_path, targets=["hardened"])).path)
    assert left.run.results[0].bookings == 1 and right.run.results[0].bookings == 0
    assert left.run.results[0].findings[0].outcome == "FAILED"
    assert right.run.results[0].findings[0].outcome == "PASSED"
    improved = compare(left, right, output=tmp_path)
    assert improved.status == 0 and improved.improvements == 2
    regressed = compare(right, left, output=tmp_path)
    assert regressed.status == 1 and regressed.regressions == 2
    assert main(["replay", str(right.run.path), "--output", str(tmp_path)]) == 0


def test_timing_budget(both: Archive, tmp_path: Path) -> None:
    # Use an explicit controlled duration, independent of scheduler speed.
    from dataclasses import replace

    base = both.run.results[0]
    candidate = both.run.results[1]
    both.run.results[1] = replace(candidate, elapsed_ns=base.elapsed_ns + 2_000_000)
    assert compare(both, both, output=tmp_path, max_median_increase_ms=2).status == 0
    limited = compare(both, both, output=tmp_path, max_median_increase_ms=1)
    assert limited.status == 1
    assert ET.parse(limited.path / "junit.xml").getroot().get("failures") == "1"
    with pytest.raises(ValueError):
        compare(both, both, output=tmp_path, max_median_increase_ms=float("nan"))


def test_error_and_skipped_junit(tmp_path: Path) -> None:
    case = demo_cases()[0].model_copy(update={"requires": ["interruption"]})
    skip = asyncio.run(run([case], output=tmp_path))
    assert main(["inspect", str(skip.path)]) == 4
    assert ET.parse(skip.path / "junit.xml").find("./testcase/failure[@type='SKIPPED']") is not None

    async def failed(session: object) -> None:
        raise RuntimeError("private")

    failed_run = asyncio.run(run([demo_cases()[0]], output=tmp_path, _runner=failed))
    assert main(["inspect", str(failed_run.path)]) == 3
    assert ET.parse(failed_run.path / "junit.xml").getroot().get("errors") == "6"
    assert main(["replay", str(failed_run.path)]) == 2


def test_full_cli_freezes_original(both: Archive, tmp_path: Path) -> None:
    path = both.run.path
    snapshot = (path / "integrity.json").read_bytes()
    assert (
        main(["replay", str(path), "--output", str(tmp_path)]) == 1
    )  # intentional baseline duplicate
    assert (path / "integrity.json").read_bytes() == snapshot
    archived = load(path)
    assert len(archived.events) == 2


@pytest.mark.parametrize(
    "field", ["seed", "rms", "duration_s", "rail_samples", "peak", "request", "reply"]
)
def test_archive_binds_media_and_metadata_to_trial(both: Archive, field: str) -> None:
    path = both.run.path
    if field in ("request", "reply"):
        events = [json.loads(line) for line in (path / "events.jsonl").read_bytes().splitlines()]
        if field == "request":
            requests = [e for e in events if e["body"].get("role") == "request"]
            requests[0]["body"] = next(e["body"] for e in requests if e["attempt"] == 2)
        else:
            replies = [e for e in events if e["body"].get("role") == "response"]
            replies[0]["body"] = next(e["body"] for e in replies if e["attempt"] == 2)
            heard = [e for e in events if e["body"]["kind"] == "caller.observed"]
            heard[0]["body"] = next(e["body"] for e in heard if e["attempt"] == 2)
        replace_recording(
            path, "events.jsonl", b"".join(json.dumps(e).encode() + b"\n" for e in events)
        )
    else:
        plan = json.loads((path / "plan.json").read_bytes())
        trial = plan["trials"][0]
        if field == "seed":
            trial["seed"] += 1
        else:
            trial["output"][field] += 1
        replace_recording(path, "plan.json", json.dumps(plan).encode())
    with pytest.raises(ValueError):
        load(path)


def test_replay_mismatch_survives_reinspection_and_comparison(tmp_path: Path) -> None:
    from voxfuzz.studio import _details

    path = asyncio.run(run(demo_cases()[:1], output=tmp_path)).path
    events = [json.loads(line) for line in (path / "events.jsonl").read_bytes().splitlines()]
    turn = next(e["body"] for e in events if e["body"]["kind"] == "turn.request")
    turn["text"] = "Different fictional request"
    replace_recording(
        path, "events.jsonl", b"".join(json.dumps(e).encode() + b"\n" for e in events)
    )
    original = load(path)
    outcome = asyncio.run(replay(original, output=tmp_path))
    assert outcome.differences
    assert main(["inspect", str(outcome.run.path)]) == 1
    assert _details(outcome.run.path)[0]["replay_mismatch"]
    comparison = compare(original, load(outcome.run.path), output=tmp_path)
    assert comparison.status == 1
    assert ET.parse(comparison.path / "junit.xml").getroot().get("failures") == "1"
