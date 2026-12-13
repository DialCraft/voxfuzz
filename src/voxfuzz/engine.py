"""Local execution, bounded concurrency and portable run finalization."""

import asyncio
import hashlib
import json
import platform
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

import numpy as np

from . import __version__
from .adapters import (
    SIMULATOR,
    AdapterSpec,
    Recording,
    Session,
    SimulatorAdapter,
    VoiceAdapter,
)
from .audio import PROCESSING_VERSION, Clip, digest, read_wav, transform
from .contracts import (
    Body,
    Event,
    Finding,
    LedgerClosed,
    Lifecycle,
    Scenario,
    State,
    Target,
    source_of,
)
from .evaluation import evaluate, metrics
from .reporting import write_junit
from .simulator import load_fixtures, store_clip

CAPABILITIES = SIMULATOR.capabilities
Runner = Callable[[Session], Awaitable[None]]


@dataclass(frozen=True)
class Job:
    scenario: Scenario
    target: Target
    trial: int
    seed: int
    source: Recording
    delivered: Recording

    @property
    def id(self) -> str:
        return f"{self.scenario.id}.{self.trial}.{self.target}"


@dataclass(frozen=True)
class Result:
    session_id: str
    scenario: str
    target: Target
    trial: int
    state: State
    reason: str | None
    elapsed_ns: int
    bookings: int | None
    findings: list[Finding]

    def summary(self) -> dict[str, object]:
        return {
            "session_id": self.session_id,
            "scenario": self.scenario,
            "target": self.target,
            "trial": self.trial,
            "state": self.state,
            "reason": self.reason,
            "elapsed_ns": self.elapsed_ns,
            "bookings": self.bookings,
            "checks": {f.check: f.outcome for f in self.findings},
        }


@dataclass(frozen=True)
class Run:
    path: Path
    results: list[Result]


def _json(path: Path, obj: object) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(obj, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf8",
        newline="\n",
    )
    tmp.replace(path)


def trial_seed(case: Scenario, trial: int) -> int:
    material = f"{case.seed}/{case.id}/{case.revision}/{trial}".encode()
    return int.from_bytes(hashlib.sha256(material).digest()[:8], "big")


def _prepare(
    root: Path,
    cases: list[Scenario],
    targets: Sequence[Target],
    fixture_root: Path,
    stop: threading.Event,
    spec: AdapterSpec,
    sources: dict[str, tuple[Clip, str]] | None,
) -> tuple[list[Job], dict[str, Recording]]:
    fixtures = load_fixtures(root)
    plans = []
    jobs = []
    for case in cases:
        if stop.is_set():
            break
        custom = case.confirmation != "bundled"
        if custom:
            if sources is None:
                raw, input_hash = read_wav(fixture_root.resolve() / case.confirmation)
            else:
                raw, input_hash = sources[case.id]
            source = store_clip(root, f"audio/{case.id}/source.wav", raw, "[user-provided audio]")
        else:
            source = fixtures["confirmation" if case.verified else "denied"]
            input_hash = source.sha256

        for trial in range(1, case.repetitions + 1):
            if stop.is_set():
                break
            seed = trial_seed(case, trial)
            derived = transform(source.clip, case.conditions, seed, fixtures["background"].clip)
            output = store_clip(root, f"audio/{case.id}/trial-{trial}.wav", derived, source.text)
            plans.append(
                {
                    "scenario": case.model_dump(),
                    "scenario_sha256": case.fingerprint(),
                    "trial": trial,
                    "seed": seed,
                    "input_sha256": input_hash,
                    "source": {"file": source.file, **source.clip.stats()},
                    "output": {"file": output.file, **derived.stats()},
                    "origin": "user-provided" if custom else "synthetic",
                }
            )
            for target in targets:
                jobs.append(Job(case, target, trial, seed, source, output))
    _json(
        root / "plan.json",
        {
            "schema_version": 1,
            "mode": spec.mode,
            "adapter": spec.name,
            "processor": PROCESSING_VERSION,
            "rng": "PCG64",
            "evaluator_version": 1,
            "trials": plans,
            "targets": {t: digest(f"{spec.name}/{__version__}/{t}".encode()) for t in targets},
            "capabilities": sorted(spec.capabilities),
        },
    )
    return jobs, fixtures


class Journal:
    """Emission is synchronous on the event loop. No event stream is shared across runs."""

    def __init__(self, stream: TextIO, run_id: str, session_id: str):
        self.stream = stream
        self.run_id = run_id
        self.session_id = session_id
        self.start = time.monotonic_ns()
        self.events: list[Event] = []
        self.closed = False

    def append(self, body: Body, attempt: int = 0) -> None:
        if self.closed:
            raise RuntimeError("session closed")
        seq = len(self.events) + 1
        if seq >= 10_000 and not isinstance(body, Lifecycle):
            raise RuntimeError("event limit exceeded")
        event = Event(
            run_id=self.run_id,
            session_id=self.session_id,
            sequence=seq,
            event_id=f"{self.session_id}:{seq}",
            elapsed_ns=time.monotonic_ns() - self.start,
            source=source_of(body),
            body=body,
            attempt=attempt,
        )
        self.stream.write(event.model_dump_json() + "\n")
        self.events.append(event)


async def _session(
    job: Job,
    fixtures: dict[str, Recording],
    log: Journal,
    runner: Runner,
    spec: AdapterSpec,
    root: Path,
    cancelled: bool = False,
) -> Result:
    def emit(body: Body, attempt: int) -> None:
        if isinstance(body, Lifecycle):
            raise ValueError("only the engine may emit lifecycle events")
        # Freeze list-valued observations at the same instant as the JSONL write.
        log.append(body.model_copy(deep=True), attempt)

    def save_reply(clip: Clip) -> Recording:
        if log.closed:
            raise RuntimeError("session closed")
        name = f"audio/{job.id}/received.wav"
        if (root / name).exists():
            raise ValueError("only one captured reply is supported per session")
        return store_clip(root, name, clip, "[recorded audio]")

    log.append(Lifecycle(kind="session.started"))
    state: State = "completed"
    reason = None
    missing = sorted(set(job.scenario.requires) - spec.capabilities)
    try:
        if cancelled:
            state = "cancelled"
        elif missing:
            state, reason = "skipped", "Missing capabilities: " + ", ".join(missing)
        else:
            session = Session(
                job.scenario.model_copy(deep=True),
                job.target,
                dict(fixtures),
                job.delivered,
                job.source,
                emit,
                save_reply,
            )
            deadline = asyncio.get_running_loop().time() + job.scenario.timeout_s
            async with asyncio.timeout_at(deadline) as timeout:
                # An adapter may cancel its own task. Keep the worker and
                # the remaining queue independent of that cancellation.
                await asyncio.ensure_future(runner(session))
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise asyncio.CancelledError
            if timeout.expired() or asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError
    except TimeoutError:
        state, reason = "timed_out", "Session exceeded its deadline"
    except asyncio.CancelledError:
        # The parent propagates cancellation after all child journals are finalized.
        state, reason = "cancelled", "Session interrupted"
    except Exception as exc:
        state, reason = "error", type(exc).__name__
    log.append(Lifecycle(kind="session.closed", state=state, reason=reason))
    log.closed = True
    log.stream.flush()
    findings = evaluate(
        job.scenario, log.events, capabilities=spec.capabilities, media_only=spec.mode == "live"
    )
    ledger = [e.body for e in log.events if isinstance(e.body, LedgerClosed)]
    count = (
        len(ledger[0].record_ids)
        if "ledger" in spec.capabilities
        and len(ledger) == 1
        and ledger[0].complete
        and not ledger[0].pending
        else None
    )
    return Result(
        job.id,
        job.scenario.id,
        job.target,
        job.trial,
        state,
        reason,
        log.events[-1].elapsed_ns,
        count,
        findings,
    )


def _finalize(
    root: Path, results: list[Result], manifest: dict[str, object], interrupted: bool
) -> None:
    all_findings = []
    with (root / "findings.jsonl").open("w", encoding="utf8", newline="\n") as stream:
        for r in results:
            for f in r.findings:
                all_findings.append(f)
                stream.write(json.dumps({"session_id": r.session_id, **f.model_dump()}) + "\n")
    completed = sum(r.state == "completed" for r in results)
    by_case = {(r.scenario, r.trial, r.target): r for r in results}
    comparison = []
    for base in results:
        if base.target != "baseline":
            continue
        other = by_case.get((base.scenario, base.trial, "hardened"))
        if other:
            comparison.append(
                {
                    "scenario": base.scenario,
                    "trial": base.trial,
                    "baseline": base.session_id,
                    "hardened": other.session_id,
                    "changes": [
                        {"check": a.check, "before": a.outcome, "after": b.outcome}
                        for a, b in zip(base.findings, other.findings, strict=True)
                        if a.outcome != b.outcome
                    ],
                }
            )
    report = {
        "schema_version": 1,
        "run_id": root.name,
        "mode": manifest["mode"],
        "execution": {
            "scheduled": len(results),
            "completed": completed,
            "success_rate": completed / len(results),
        },
        "evaluation": metrics(all_findings),
        "by_target": {
            t: metrics([f for r in results if r.target == t for f in r.findings])
            for t in sorted({r.target for r in results})
        },
        "sessions": [r.summary() for r in results],
        "comparison": comparison,
    }
    _json(root / "report.json", report)
    write_junit(root / "junit.xml", results)
    status = (
        "interrupted" if interrupted else "completed" if completed == len(results) else "partial"
    )
    _json(
        root / "manifest.json",
        {**manifest, "state": status, "ended_at": datetime.now(UTC).isoformat()},
    )
    _json(
        root / "integrity.json",
        {
            p.relative_to(root).as_posix(): digest(p.read_bytes())
            for p in root.rglob("*")
            if p.is_file() and not p.is_symlink()
        },
    )


async def run(
    scenarios: Sequence[Scenario],
    *,
    output: Path = Path("runs"),
    targets: Sequence[Target] | None = None,
    adapter: VoiceAdapter | None = None,
    concurrency: int = 4,
    fixture_root: Path = Path("."),
    _runner: Runner | None = None,
    _sources: dict[str, tuple[Clip, str]] | None = None,
) -> Run:
    """Execute explicit, capability-checked sessions. No adapter selection from scenario data."""
    selected = SimulatorAdapter() if adapter is None else adapter
    spec = selected.spec
    if not isinstance(spec, AdapterSpec) or (spec.name == SIMULATOR.name and spec != SIMULATOR):
        raise ValueError("unsupported adapter profile")
    runner = _runner or selected.execute
    targets = spec.targets if targets is None else tuple(targets)
    cases = [Scenario.model_validate(s.model_dump()) for s in scenarios]
    if not cases or len({s.id for s in cases}) != len(cases):
        raise ValueError("provide unique scenario IDs")
    if not targets or len(set(targets)) != len(targets) or set(targets) - set(spec.targets):
        raise ValueError("expected unique adapter targets")
    if spec.mode == "live":
        from .adapters.livekit import test_case

        if cases != [test_case()] or _sources is not None or _runner is not None:
            raise ValueError("live tests accept one synthetic trial only")
    if not 1 <= concurrency <= 16 or sum(c.repetitions for c in cases) * len(targets) > 200:
        raise ValueError("concurrency must be 1..16 with at most 200 scheduled sessions")
    root = (await asyncio.to_thread(output.resolve)) / uuid.uuid4().hex
    root.mkdir(parents=True)
    manifest: dict[str, object] = {
        "schema_version": 1,
        "mode": spec.mode,
        "run_id": root.name,
        "framework": __version__,
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "platform": platform.system(),
        "started_at": datetime.now(UTC).isoformat(),
        "state": "initializing",
    }
    _json(root / "manifest.json", manifest)
    stop = threading.Event()
    preparation = asyncio.create_task(
        asyncio.to_thread(_prepare, root, cases, tuple(targets), fixture_root, stop, spec, _sources)
    )
    try:
        jobs, fixtures = await asyncio.shield(preparation)
    except asyncio.CancelledError:
        # A thread cannot be cancelled mid-write. Stop at the next trial and join it.
        stop.set()
        await asyncio.gather(preparation, return_exceptions=True)
        _json(root / "manifest.json", {**manifest, "state": "interrupted"})
        raise
    except Exception as exc:
        _json(
            root / "manifest.json",
            {
                **manifest,
                "state": "error",
                "reason": type(exc).__name__,
            },
        )
        raise

    _json(root / "manifest.json", {**manifest, "state": "running"})
    ongoing = iter(jobs)
    done: dict[str, Result] = {}
    interrupted = False
    with (root / "events.jsonl").open("w", encoding="utf8", newline="\n") as stream:

        async def worker() -> None:
            for job in ongoing:
                res = await _session(
                    job, fixtures, Journal(stream, root.name, job.id), runner, spec, root
                )
                done[job.id] = res
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    break

        try:
            async with asyncio.TaskGroup() as group:
                for _ in range(min(concurrency, len(jobs))):
                    group.create_task(worker())
        except asyncio.CancelledError:
            interrupted = True
        for job in jobs:
            if job.id not in done:
                done[job.id] = await _session(
                    job,
                    fixtures,
                    Journal(stream, root.name, job.id),
                    runner,
                    spec,
                    root,
                    cancelled=True,
                )
    results = [done[job.id] for job in jobs]
    _finalize(root, results, manifest, interrupted)
    if interrupted:
        raise asyncio.CancelledError
    return Run(root, results)
