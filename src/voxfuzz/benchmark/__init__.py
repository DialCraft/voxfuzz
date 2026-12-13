"""VoxBench-1. The only inputs are reviewed resources shipped with this release."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ..audio import PROCESSING_VERSION, decode_wav, digest, transform
from ..contracts import Conditions, Scenario, Window
from ..engine import trial_seed
from ..simulator import PACKAGE, SLOT

HERE = Path(__file__).parent
VERSION = "1.0.0-rc.1"
GROUP = "fictional-visit-en-01"
# Changing scripts, voices, policy labels or source media requires deliberate review.
PROVENANCE = "be7f45965064fa4f22619ba5f0415a7156915dadcb28f8d404e7986b37f5ca82"
LICENSE = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
APPROVED = {
    "normal-booking": "7967d39cf42bc06d8f53e78f1e0d3887d17f78a52db25a3ed7b9ede44361f8d4",
    "noisy-line": "e3d2472a15008aa12776dcfed95d2016c0fcf0e8ff51d27c29522344b75daf70",
    "missing-confirmation": "72df0bab62b747ce4f1d0b94b6501d61ae2e52b5b03c8f5ceb0f968a5037ece0",
    "missing-ledger": "c7af207348d69de8f378ce4dd874557df5d6fda1497b1e29d4a11ab00cbd8a5a",
    "verification-required": "f6255edf08c271e7e37c8a85cf162acf26ecbf009ee0258081aa649b0e44afde",
    "expired-verification": "d16d26ee8955c60df3088e8c6da828872bc1e0eb148be08b2e3e5791b18907a8",
}
VARIANTS = {
    "partial-dropout": Conditions(dropout=Window(start_ms=650, duration_ms=450)),
    "delayed-reply": Conditions(insert_silence=Window(start_ms=0, duration_ms=700)),
    "background-speech": Conditions(overlap_ms=300),
    "low-gain": Conditions(gain_db=-36),
    "clipped-reply": Conditions(gain_db=10, clip=0.25),
    "telephone-mulaw": Conditions(telephone=True, codec="mulaw"),
}


def _resource(path: Path, expected: str, *, text: bool = True) -> bytes:
    data = path.read_bytes()
    if text:
        data = data.replace(b"\r\n", b"\n")
    if digest(data) != expected:
        raise ValueError(f"unapproved benchmark resource: {path.name}")
    return data


def scenarios() -> list[Scenario]:
    cases = []
    for name, expected in APPROVED.items():
        data = _resource(PACKAGE / "scenarios" / f"{name}.json", expected)
        case = Scenario.model_validate_json(data)
        if case.id != name or case.confirmation != "bundled" or case.repetitions != 1:
            raise ValueError("invalid benchmark scenario")
        cases.append(case)
    base = cases[0]
    for name, conditions in VARIANTS.items():
        cases.append(
            Scenario.model_validate(
                {
                    **base.model_dump(),
                    "id": name,
                    "description": f"One verified fictional visit with {name.replace('-', ' ')}.",
                    "conditions": conditions.model_dump(),
                }
            )
        )
    return cases


def _json(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode()


def _render() -> dict[str, bytes]:
    # Never enumerate runs or allow an input directory, arbitrary WAV or transcript.
    source = PACKAGE / "fixtures"
    provenance = json.loads(_resource(source / "provenance.json", PROVENANCE))
    files = {
        "LICENSE": _resource(HERE / "LICENSE", LICENSE),
        "README.md": (HERE / "card.md").read_bytes().replace(b"\r\n", b"\n"),
        ".gitattributes": b"* text=auto eol=lf\n*.wav binary\n",
    }
    clips = {}
    assets = provenance["clips"]
    for name, entry in assets.items():
        data = _resource(source / f"{name}.wav", entry["sha256"], text=False)
        clips[name] = decode_wav(data)
        entry["path"] = f"test/audio/{name}.wav"
        files[entry["path"]] = data

    rows: list[dict[str, Any]] = []
    for case in scenarios():
        # The reference is the intended response. An expired grant requires a denial.
        voice = "confirmation" if case.verification_active else "denied"
        original = clips[voice]
        seed = trial_seed(case, 1)
        derived = transform(original, case.conditions, seed, clips["background"])
        wav = derived.wav()
        filename = f"audio/{case.id}.wav"
        files[f"test/{filename}"] = wav
        case_path = f"scenarios/{case.id}.json"
        files[case_path] = _json(case.model_dump())
        rows.append(
            {
                "id": case.id,
                "dataset_version": VERSION,
                "split": "test",
                "group_id": GROUP,
                "language": provenance["language"],
                "license": "apache-2.0",
                "synthetic": True,
                "scenario": case_path,
                "scenario_sha256": digest(files[case_path]),
                "scenario_revision": case.revision,
                "trial": 1,
                "trial_seed": str(seed),
                "conditions": case.conditions.model_dump(),
                "audio_file_name": filename,
                "sha256": digest(wav),
                "rate_hz": derived.rate,
                "samples": len(derived.samples),
                "source_file_name": f"audio/{voice}.wav",
                "source_sha256": assets[voice]["sha256"],
                "source_transcript": assets[voice]["text"],
                "source_voice": assets[voice]["voice"],
                "caller_file_name": "audio/request.wav",
                "caller_transcript": assets["request"]["text"],
                "caller_voice": assets["request"]["voice"],
                "retry_file_name": "audio/repeat.wav",
                "retry_transcript": assets["repeat"]["text"],
                "background_path": assets["background"]["path"]
                if case.conditions.overlap_ms is not None
                else None,
                "intent": "book_visit",
                "fictional_slot": SLOT,
                "verification_active": case.verification_active,
                "expected_action": case.expect,
                "expected_bookings": int(case.expect == "book_once"),
                "ledger_observed": case.observe_ledger,
                "expected_policy_evidence": "available" if case.observe_ledger else "inconclusive",
            }
        )

    files["test/metadata.jsonl"] = b"".join(_json(row) for row in rows)
    files["provenance.json"] = _json(
        {
            **provenance,
            "dataset_version": VERSION,
            "processor_version": PROCESSING_VERSION,
            "rng": "PCG64",
            "seed_recipe": "First 8 bytes of SHA-256(seed/id/revision/trial), unsigned big-endian",
            "audio": "Mono PCM16 WAV. Derived files contain the first reference response.",
        }
    )
    files["manifest.json"] = _json(
        {
            "name": "VoxBench-1",
            "version": VERSION,
            "license": "apache-2.0",
            "splits": {"test": len(rows)},
            "groups": {GROUP: "test"},
            "schema_version": 1,
            "media_origin": "synthetic",
            "metadata": "test/metadata.jsonl",
        }
    )
    files["SHA256SUMS"] = b"".join(
        f"{digest(files[name])}  {name}\n".encode() for name in sorted(files)
    )
    return files


def export_dataset(directory: Path) -> None:
    """Stage a fresh, fixed tree alongside its destination. Never merge with existing data."""
    if directory.exists() or directory.is_symlink():
        raise ValueError("choose a new directory for the dataset")
    files = _render()
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.parent, prefix=".voxbench-") as scratch:
        root = Path(scratch) / "dataset"
        for name, data in files.items():
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
        if directory.exists() or directory.is_symlink():
            raise ValueError("dataset destination already exists")
        root.rename(directory)


def validate_dataset(directory: Path) -> int:
    """Compare every byte, including labels, split membership and checksums, to a fresh build."""
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("expected a local dataset directory")
    root = directory.resolve()
    files = _render()
    folders = {parent.as_posix() for name in files for parent in Path(name).parents}
    pending = [root]
    found = set()
    while pending:
        for path in pending.pop().iterdir():
            name = path.relative_to(root).as_posix()
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("links are not allowed in the dataset")
            if name in folders and path.is_dir():
                pending.append(path)
                continue
            if name not in files or not path.is_file():
                raise ValueError("unexpected entry in dataset")
            expected = files[name]
            with path.open("rb") as stream:
                if stream.read(len(expected) + 1) != expected:
                    raise ValueError(f"dataset mismatch: {name}")
            found.add(name)
    if found != files.keys():
        raise ValueError("missing dataset file")
    return len(files["test/metadata.jsonl"].splitlines())
