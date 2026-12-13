"""Check candidate contents against this checkout and write a local SHA-256 index."""

import argparse
import base64
import csv
import hashlib
import io
import tarfile
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path

from voxfuzz.benchmark import validate_dataset

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf8"))["project"]
VERSION = PROJECT["version"]
STEM = f"voxfuzz-{VERSION}"
INFO = f"{STEM}.dist-info"
RESOURCES = (
    "*.py",
    "adapters/*.py",
    "guard/*.py",
    "studio/__init__.py",
    "studio/assets/studio.js",
    "studio/assets/studio.css",
    "studio/assets/index.html",
    "benchmark/__init__.py",
    "benchmark/card.md",
    "benchmark/LICENSE",
    "scenarios/*.json",
    "fixtures/provenance.json",
    "fixtures/request.wav",
    "fixtures/repeat.wav",
    "fixtures/confirmation.wav",
    "fixtures/denied.wav",
    "fixtures/background.wav",
)
DOCUMENTS = (
    "LICENSE",
    "README.md",
    "docs/pypi.md",
    "docs/guide.md",
    "docs/release.md",
    "docs/images/studio.jpg",
    "docs/images/evidence.jpg",
    "CONTRIBUTING.md",
    "CHANGELOG.md",
    "SECURITY.md",
    "pyproject.toml",
    "uv.lock",
    "tests/test_*.py",
    "examples/guard.py",
    "examples/livekit_mock.py",
    "examples/ci.yml",
    ".github/workflows/ci.yml",
    "tools/check_release.py",
    "tools/check_dataset.py",
    "tools/make_fixtures.py",
)


def sources(folder: Path, patterns: tuple[str, ...]) -> dict[str, bytes]:
    result = {}
    for pattern in patterns:
        matches = list(folder.glob(pattern))
        if not matches:
            raise ValueError(f"missing source {pattern}")
        for path in matches:
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"unexpected source {path}")
            result[path.relative_to(folder).as_posix()] = path.read_bytes()
    return result


def check(data: dict[str, bytes], wanted: dict[str, bytes], metadata: str) -> None:
    if data.keys() != wanted.keys() | {metadata}:
        raise ValueError(f"unexpected file list: {data.keys() ^ (wanted.keys() | {metadata})}")
    for name, content in wanted.items():
        if data[name] != content:
            raise ValueError(f"distribution differs from checkout: {name}")
    msg = BytesParser().parsebytes(data[metadata])
    extras = PROJECT["optional-dependencies"]
    required = PROJECT["dependencies"] + [
        f"{dep} ; extra == '{group}'" for group, deps in extras.items() for dep in deps
    ]
    fields = {
        "Name": [PROJECT["name"]],
        "Version": [VERSION],
        "Summary": [PROJECT["description"]],
        "License-Expression": [PROJECT["license"]],
        "License-File": PROJECT["license-files"],
        "Requires-Python": [PROJECT["requires-python"]],
        "Requires-Dist": required,
        "Provides-Extra": list(extras),
        "Classifier": PROJECT["classifiers"],
    }
    for key, values in fields.items():
        if sorted(msg.get_all(key, [])) != sorted(values):
            raise ValueError(f"distribution metadata mismatch: {key}")
    description = (ROOT / PROJECT["readme"]).read_text(encoding="utf8")
    if (
        msg.get_payload(decode=True).decode("utf8").replace("\r\n", "\n").strip()
        != description.strip()
    ):
        raise ValueError("distribution description mismatch")


def check_wheel(files: dict[str, bytes]) -> None:
    """Check generated entries against the project before trusting the release index."""
    record, commands, wheel = (f"{INFO}/{name}" for name in ("RECORD", "entry_points.txt", "WHEEL"))
    if not all(files.get(name) for name in (record, commands, wheel)):
        raise ValueError("missing wheel metadata")
    scripts = ["[console_scripts]", *(f"{k} = {v}" for k, v in PROJECT["scripts"].items())]
    if files[commands].decode().strip().splitlines() != scripts:
        raise ValueError("unexpected console scripts")
    meta = BytesParser().parsebytes(files[wheel])
    if (
        meta.get_all("Wheel-Version") != ["1.0"]
        or meta.get_all("Root-Is-Purelib") != ["true"]
        or meta.get_all("Tag") != ["py3-none-any"]
    ):
        raise ValueError("wrong wheel compatibility metadata")
    expected = {record: ("", "")}
    for name, content in files.items():
        if name != record:
            encoded = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=")
            expected[name] = ("sha256=" + encoded.decode("ascii"), str(len(content)))
    for row in csv.reader(io.StringIO(files[record].decode("utf8")), strict=True):
        if len(row) != 3 or expected.pop(row[0], None) != (row[1], row[2]):
            raise ValueError("invalid wheel RECORD entry")
    if expected:
        raise ValueError("incomplete wheel RECORD")
    for name in (record, commands, wheel):
        del files[name]


def check_sdist_project(files: dict[str, bytes], checkout: bytes) -> None:
    """uv_build 0.13 ships the original TOML and a TOML 1.0 rendering."""
    if files.get("pyproject.toml.orig") != checkout:
        raise ValueError("missing or modified original pyproject.toml")
    rendered = files.get("pyproject.toml")
    if not rendered or tomllib.loads(rendered.decode()) != tomllib.loads(checkout.decode()):
        raise ValueError("source distribution changed pyproject.toml settings")


def verify(folder: Path) -> None:
    if {p.name for p in folder.iterdir()} - {"packages", "voxbench-1", "SHA256SUMS"}:
        raise ValueError("unexpected release files")
    folder = folder.resolve(strict=True)
    packages = folder / "packages"
    for part in (packages, folder / "voxbench-1"):
        if part.is_symlink() or part.resolve() != part or not part.is_dir():
            raise ValueError("expected local release directories")
    ignore = packages / ".gitignore"
    if ignore.is_symlink() or (ignore.exists() and ignore.read_bytes().strip() != b"*"):
        raise ValueError("unexpected package ignore file")
    wheel = packages / f"{STEM}-py3-none-any.whl"
    source = packages / f"{STEM}.tar.gz"
    if {p.name for p in packages.iterdir()} - {wheel.name, source.name, ".gitignore"}:
        raise ValueError("choose a fresh package directory for this candidate")
    if wheel.is_symlink() or source.is_symlink():
        raise ValueError("linked distribution")
    pkg = sources(ROOT / "src" / "voxfuzz", RESOURCES)
    docs = sources(ROOT, DOCUMENTS)
    expected = {f"voxfuzz/{name}": data for name, data in pkg.items()}
    expected[f"{INFO}/licenses/LICENSE"] = docs["LICENSE"]
    with zipfile.ZipFile(wheel) as z:
        files = {entry.filename: z.read(entry) for entry in z.infolist() if not entry.is_dir()}
        if len(files) != sum(not entry.is_dir() for entry in z.infolist()):
            raise ValueError("duplicate wheel entries")
    check_wheel(files)
    check(files, expected, f"{INFO}/METADATA")
    with tarfile.open(source, "r:gz") as tar:
        files = {}
        for item in tar:
            if item.isdir():
                continue
            name = item.name.removeprefix(STEM + "/")
            if not item.isfile() or name == item.name or name in files:
                raise ValueError("unexpected source archive member")
            stream = tar.extractfile(item)
            if stream is None:
                raise ValueError("unreadable source archive member")
            files[name] = stream.read()
    check_sdist_project(files, docs["pyproject.toml"])
    # The rendered copy has been compared structurally. Check the original and
    # all remaining archive members byte for byte against the checkout.
    del files["pyproject.toml"]
    docs["pyproject.toml.orig"] = docs.pop("pyproject.toml")
    check(files, docs | {f"src/voxfuzz/{name}": data for name, data in pkg.items()}, "PKG-INFO")
    count = validate_dataset(folder / "voxbench-1")
    # The benchmark checksum manifest covers every other dataset file.
    lines = []
    for path in (wheel, source, folder / "voxbench-1" / "SHA256SUMS"):
        lines.append(
            hashlib.sha256(path.read_bytes()).hexdigest()
            + "  "
            + path.relative_to(folder).as_posix()
        )
    index = folder / "SHA256SUMS"
    if index.is_symlink():
        raise ValueError("linked release index")
    payload = "\n".join(lines) + "\n"
    if index.exists():
        if index.read_bytes() != payload.encode():
            raise ValueError("existing index disagrees with candidate, use a new output directory")
    else:
        with index.open("x", encoding="ascii", newline="\n") as out:
            out.write(payload)
    print(f"Verified {STEM} wheel, sdist and {count} synthetic cases. Index: {index}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    verify(parser.parse_args().directory)
