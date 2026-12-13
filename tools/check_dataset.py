"""Optional local interoperability check. Install datasets[audio] in an isolated test environment."""

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory


def verify(path: Path) -> None:
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    from datasets import Audio, load_dataset
    from huggingface_hub import DatasetCard

    root = path.resolve(strict=True)
    card = DatasetCard.load(root / "README.md")
    if card.data.license != "apache-2.0" or card.data.configs[0]["data_files"] != [
        {"split": "test", "path": "test/**"}
    ]:
        raise ValueError("unexpected license or split")
    rows = [json.loads(line) for line in (root / "test/metadata.jsonl").read_bytes().splitlines()]
    clips = json.loads((root / "provenance.json").read_bytes())["clips"]
    for name, clip in clips.items():
        if (
            clip["path"] != f"test/audio/{name}.wav"
            or sha256((root / clip["path"]).read_bytes()).hexdigest() != clip["sha256"]
        ):
            raise ValueError("mismatched synthetic source")
    with TemporaryDirectory() as cache:
        ds = load_dataset(str(root), split="test", cache_dir=cache)
        if len(ds) != len(rows) or len(rows) != 12:
            raise ValueError("unexpected dataset size")
        columns = ("audio", "source", "caller", "retry")
        for name in columns:
            ds = ds.cast_column(name, Audio(decode=False))
        for item, expected in zip(ds, rows, strict=True):
            if item["id"] != expected["id"] or item["split"] != "test":
                raise ValueError("inconsistent scenario or split")
            for column in columns:
                field = item[column]
                audio = root / "test" / expected[column + "_file_name"]
                if (
                    not audio.resolve().is_relative_to(root / "test/audio")
                    or not field
                    or Path(field["path"]).resolve() != audio.resolve()
                ):
                    raise ValueError(f"mismatched {column} audio reference")
                if column != "audio":
                    source = clips[audio.stem]
                    if (
                        item[column + "_transcript"] != source["text"]
                        or sha256(audio.read_bytes()).hexdigest() != source["sha256"]
                    ):
                        raise ValueError("mismatched synthetic transcript or audio")
                if column in ("audio", "source"):
                    key = "sha256" if column == "audio" else "source_sha256"
                    if sha256(audio.read_bytes()).hexdigest() != item[key]:
                        raise ValueError("mismatched audio hash")
        decoded = ds.cast_column("audio", Audio())
        for row in decoded:
            samples = row["audio"].get_all_samples()
            if samples.sample_rate != row["rate_hz"] or samples.data.shape[-1] != row["samples"]:
                raise ValueError("decoded response length or sample rate mismatch")
        print(f"Verified {len(ds)} decoded replies and {len(ds) * len(columns)} audio references.")
        # Release Arrow file handles before deleting the temporary cache on Windows.
        del decoded, ds


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    verify(parser.parse_args().directory)
