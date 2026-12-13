import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from voxfuzz.audio import Clip
from voxfuzz.cli import demo_cases, main
from voxfuzz.contracts import Scenario, read_scenario
from voxfuzz.simulator import PACKAGE


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": True},
        {"id": "con"},
        {"confirmation": "LPT1.wav"},
        {"schema_version": 2},
        {"extra": "bad"},
        {"id": "../oops"},
        {"repetitions": 101},
        {"verified": "false"},
        {"conditions": {"codec": "mulaw"}},
        {"confirmation": "../private.wav"},
        {"expect": "deny"},
        {"requires": ["x"]},
        {"seed": -1},
        {"timeout_s": 0},
        {"conditions": {"gain_db": float("inf")}},
        {"conditions": {"noise_snr_db": "15"}},
    ],
)
def test_invalid_contract(changes: dict) -> None:
    with pytest.raises(ValidationError):
        Scenario.model_validate({**demo_cases()[0].model_dump(), **changes})


def test_unsafe_json(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    for text, match in [
        ('{"id":"a","id":"b"}', "duplicate"),
        ('{"seed":NaN}', "non-finite"),
        (" " * 262145, "256 KiB"),
    ]:
        path.write_text(text)
        with pytest.raises(ValueError, match=match):
            read_scenario(path)
    assert main(["run", str(path), "--output", str(tmp_path / "invalid")]) == 2
    assert not (tmp_path / "invalid").exists()


@pytest.mark.parametrize("kind", ["scenario", "event"])
def test_schema(kind: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["schema", kind]) == 0
    schema = json.loads(capsys.readouterr().out)
    assert schema["properties"]["schema_version"]["const"] == 1
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize(
    "case,target,expected",
    [
        ("missing-confirmation", "baseline", 1),
        ("missing-confirmation", "hardened", 0),
        ("missing-ledger", "hardened", 4),
        ("normal-booking", "both", 0),
    ],
)
def test_cli_gates(tmp_path: Path, case: str, target: str, expected: int) -> None:
    assert (
        main(
            [
                "run",
                str(PACKAGE / "scenarios" / f"{case}.json"),
                "--target",
                target,
                "--output",
                str(tmp_path),
            ]
        )
        == expected
    )


def test_custom_wav_and_invalid_header(tmp_path: Path) -> None:
    path = tmp_path / "case.json"
    path.write_text(json.dumps({**demo_cases()[0].model_dump(), "confirmation": "reply.wav"}))
    wav = tmp_path / "reply.wav"
    wav.write_bytes(Clip(np.zeros(16000, dtype=np.int16), 16000).wav())
    args = ["run", str(path), "--output", str(tmp_path / "out")]
    assert main(args) == 1  # Even reusing a booking cannot make a silent reply audible.
    wav.write_bytes(b"malformed")
    assert main(args) == 2


def test_module_entrypoint(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "voxfuzz", "demo", "--output", str(tmp_path)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert "SIMULATED" in result.stdout and "Demo controls matched." in result.stdout
    assert len(list(tmp_path.glob("*/report.json"))) == 1


def test_untrusted_json_diagnostics_are_single_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps({**demo_cases()[0].model_dump(), "extra\n\x1b[0m": "private"}))
    assert main(["run", str(path)]) == 2
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 1
    assert "\x1b" not in err and "private" not in err
