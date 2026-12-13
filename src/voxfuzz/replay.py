"""Deterministic local re-execution with sample and event comparison."""

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .archive import Archive, load
from .audio import PROCESSING_VERSION, digest
from .engine import Run, _json, run
from .reporting import write_junit


@dataclass(frozen=True)
class Replay:
    run: Run
    differences: list[str]


def _compare(original: Archive, fresh: Run) -> Replay:
    rebuilt = load(fresh.path)
    differences = []
    if original.signature() != rebuilt.signature() or original.audio != rebuilt.audio:
        differences.append("audio or trial configuration")
    for sid, events in original.events.items():
        expected = [(e.attempt, e.source, e.body) for e in events]
        actual = [(e.attempt, e.source, e.body) for e in rebuilt.events[sid]]
        if expected != actual:
            differences.append(sid)
    outcome = {
        "source_run_id": original.manifest.run_id,
        "matched": not differences,
        "differences": differences,
        "ignored": ["run_id", "elapsed_ns", "cross-session scheduling"],
    }
    report = fresh.path / "report.json"
    _json(report, {**json.loads(report.read_bytes()), "replay": outcome})
    junit = fresh.path / "junit.xml"
    write_junit(
        junit,
        fresh.results,
        extra=[
            (
                "deterministic replay",
                not differences,
                "Changed observations: " + ", ".join(differences)
                if differences
                else "Matching audio and events",
            )
        ],
    )
    integrity = fresh.path / "integrity.json"
    _json(
        integrity,
        {
            **json.loads(integrity.read_bytes()),
            report.name: digest(report.read_bytes()),
            junit.name: digest(junit.read_bytes()),
        },
    )
    return Replay(fresh, differences)


async def replay(original: Archive, *, output: Path = Path("runs"), concurrency: int = 4) -> Replay:
    if original.manifest.mode != "simulated":
        raise ValueError("live recordings support offline inspection only")
    if original.manifest.state != "completed":
        raise ValueError("re-execution requires a completed recording")
    if original.plan.processor != PROCESSING_VERSION or original.manifest.framework != __version__:
        raise ValueError(
            "different processor or simulator version, use inspect for offline evidence"
        )
    for target, fingerprint in original.plan.targets.items():
        if fingerprint != digest(f"receptionist/{__version__}/{target}".encode()):
            raise ValueError("unrecognized target fingerprint")
    fresh = await run(
        original.scenarios,
        output=output,
        targets=tuple(original.plan.targets),
        concurrency=concurrency,
        _sources=original.inputs,
    )
    return await asyncio.to_thread(_compare, original, fresh)
