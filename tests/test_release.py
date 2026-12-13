"""Exercise the first-index release checks without requiring prebuilt distributions."""

import base64
import hashlib
import runpy
from pathlib import Path

import pytest

checker = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/check_release.py"))
INFO = checker["INFO"]


@pytest.mark.parametrize(
    "change", ["none", "missing", "duplicate", "hash", "size", "script", "tag"]
)
def test_generated_wheel_files(change: str) -> None:
    script = f"{INFO}/entry_points.txt"
    wheel = f"{INFO}/WHEEL"
    record = f"{INFO}/RECORD"
    files = {
        "voxfuzz/example.py": b"example",
        script: b"[console_scripts]\nvoxfuzz = voxfuzz.cli:main\n",
        wheel: b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    if change == "script":
        files[script] += b"unreviewed = voxfuzz.cli:missing\n"
    if change == "tag":
        files[wheel] = files[wheel].replace(b"py3-none-any", b"py3-none-win32")
    rows = []
    for name, data in files.items():
        h = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        rows.append(f"{name},sha256={h},{len(data)}\n")
    if change == "size":
        rows[0] = rows[0].replace(",7\n", ",8\n")
    if change == "missing":
        rows.pop(0)
    if change == "duplicate":
        rows.append(rows[0])
    if change == "hash":
        files["voxfuzz/example.py"] = b"changed"
    files[record] = ("".join(rows) + record + ",,\n").encode()
    if change == "none":
        checker["check_wheel"](files)
        assert files == {"voxfuzz/example.py": b"example"}
    else:
        with pytest.raises(ValueError):
            checker["check_wheel"](files)


def test_unreviewed_release_content_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "extra.txt").write_bytes(b"fictional")
    with pytest.raises(ValueError, match="unexpected release"):
        checker["verify"](tmp_path)
    assert not (tmp_path / "SHA256SUMS").exists()


def test_sdist_requires_original_bytes_and_equivalent_settings() -> None:
    original = b'[project]\nname = "voxfuzz"\n'
    normalized = b"[project]\nname='voxfuzz'\n"
    data = {"pyproject.toml": normalized, "pyproject.toml.orig": original}
    check = checker["check_sdist_project"]
    check(data, original)
    for change in (
        {"pyproject.toml.orig": normalized},
        {"pyproject.toml": normalized + b'dependencies = ["unexpected"]\n'},
        {"pyproject.toml": b""},
    ):
        with pytest.raises(ValueError, match="pyproject.toml"):
            check(data | change, original)
    with pytest.raises(ValueError, match="pyproject.toml"):
        check({"pyproject.toml": normalized}, original)
