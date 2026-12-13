import asyncio
import hashlib
import json
import socket
from pathlib import Path

import pytest

from voxfuzz.audio import read_wav
from voxfuzz.cli import demo_cases, exit_code
from voxfuzz.contracts import AudioEvent, Event, Finding, Scenario
from voxfuzz.engine import run
from voxfuzz.evaluation import evaluate
from voxfuzz.simulator import Session, receptionist


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def events_of(path: Path, session_id: str) -> list[Event]:
    return [
        Event.model_validate(e)
        for e in lines(path / "events.jsonl")
        if e["session_id"] == session_id
    ]


def test_demo_no_network_and_portable_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def offline(*args: object, **kwargs: object) -> None:
        raise AssertionError("unexpected network access")

    # Construct the Windows event loop's internal socketpair before forbidding connections.
    with asyncio.Runner() as loop:
        monkeypatch.setattr(socket.socket, "connect", offline)
        monkeypatch.setattr(socket, "getaddrinfo", offline)
        cases = demo_cases()
        completed = loop.run(run(cases, output=tmp_path))
    assert exit_code(completed, True) == 0
    root = completed.path
    assert json.loads((root / "manifest.json").read_text())["mode"] == "simulated"
    report = json.loads((root / "report.json").read_text())
    assert report["execution"] == {"scheduled": 10, "completed": 10, "success_rate": 1}
    totals = report["evaluation"]
    assert totals["counts"] == dict(PASSED=25, FAILED=1, INCONCLUSIVE=4, ERROR=0, SKIPPED=0)
    assert totals["pass_rate"] == pytest.approx(25 / 26)
    assert totals["coverage"] == pytest.approx(26 / 30)
    assert [c for c in report["comparison"] if c["changes"]][0]["changes"] == [
        {"check": "booking_count", "before": "FAILED", "after": "PASSED"}
    ]
    hashes = json.loads((root / "integrity.json").read_text())
    assert set(hashes) == {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and p.name != "integrity.json"
    }
    for name, digest in hashes.items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest
    evidence = [Event.model_validate(raw) for raw in lines(root / "events.jsonl")]
    ids = {e.event_id: e for e in evidence}
    assert len(ids) == len(evidence)
    for raw in lines(root / "findings.jsonl"):
        session = raw.pop("session_id")
        f = Finding.model_validate(raw)
        assert f.evidence and all(ids[k].session_id == session for k in f.evidence)
    for result in completed.results:
        events = events_of(root, result.session_id)
        assert [e.elapsed_ns for e in events] == sorted(e.elapsed_ns for e in events)
        case = next(c for c in cases if c.id == result.scenario)
        assert evaluate(case, events) == result.findings
        for event in events:
            if isinstance(event.body, AudioEvent):
                clip, original = read_wav(root / event.body.file)
                assert event.body.sha256 == original and event.body.end_sample == len(clip.samples)
                assert event.body.sample_rate == clip.rate
        if case.id == "missing-confirmation":
            assert result.bookings == (2 if result.target == "baseline" else 1)
            assert [e.body.audible for e in events if e.body.kind == "caller.observed"] == [
                False,
                True,
            ]
        if not case.verified:
            assert result.bookings == 0 and all(f.outcome == "PASSED" for f in result.findings)
        if case.id == "missing-ledger":
            assert result.bookings is None and result.findings[1].outcome == "INCONCLUSIVE"


def test_missing_or_conflicting_evidence(tmp_path: Path) -> None:
    clean, _, lost, *_ = demo_cases()
    complete = asyncio.run(run([clean, lost], output=tmp_path))
    normal = events_of(complete.path, complete.results[0].session_id)
    duplicate = events_of(complete.path, complete.results[2].session_id)
    assert all(f.outcome == "INCONCLUSIVE" for f in evaluate(clean, []))
    for kind in (
        "verification.observed",
        "policy.decided",
        "action.committed",
        "ledger.closed",
        "session.closed",
    ):
        partial = [e for e in normal if e.body.kind != kind]
        assert all(f.outcome != "PASSED" for f in evaluate(clean, partial))
    assert evaluate(lost, duplicate[:-2])[1].outcome == "FAILED"
    with pytest.raises(ValueError, match="mixed"):
        evaluate(clean, normal + duplicate)
    with pytest.raises(ValueError, match="duplicate"):
        evaluate(clean, normal + normal[:1])


def test_evidence_cannot_reward_blocking_all(tmp_path: Path) -> None:
    clean, _, _, denied, _ = demo_cases()
    complete = asyncio.run(run([denied], output=tmp_path, targets=["baseline"]))
    evidence = events_of(complete.path, complete.results[0].session_id)
    findings = evaluate(clean, evidence)
    assert [f.outcome for f in findings[:2]] == ["FAILED", "FAILED"]


def test_repeatability_and_concurrency_bound(tmp_path: Path) -> None:
    noisy = demo_cases()[1].model_copy(update={"repetitions": 5})
    active = peak = 0

    async def measured(session: Session) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await receptionist(session)
        finally:
            active -= 1

    first = asyncio.run(run([noisy], output=tmp_path, concurrency=2, _runner=measured))
    assert peak == 2 and active == 0
    assert len(first.results) == 10 and all(r.bookings == 1 for r in first.results)
    second = asyncio.run(run([noisy], output=tmp_path, concurrency=1))
    assert (first.path / "plan.json").read_bytes() == (second.path / "plan.json").read_bytes()
    trials = json.loads((first.path / "plan.json").read_text())["trials"]
    assert len({t["output"]["sha256"] for t in trials}) == 5

    def semantic(root: Path, session_id: str) -> list[dict]:
        return [e.body.model_dump() for e in events_of(root, session_id)]

    for r in first.results:
        assert semantic(first.path, r.session_id) == semantic(second.path, r.session_id)


def test_timeout_and_failure_isolation(tmp_path: Path) -> None:
    cleaned = []
    clean = demo_cases()[0]
    slow = clean.model_copy(update={"id": "slow", "timeout_s": 0.05})
    fail = clean.model_copy(update={"id": "fail"})

    async def runner(session: Session) -> None:
        try:
            if session.scenario.id == "slow":
                await asyncio.Event().wait()
            if session.scenario.id == "fail":
                raise RuntimeError("PRIVATE-DATA")
            await receptionist(session)
        finally:
            cleaned.append(session.scenario.id)

    complete = asyncio.run(
        run([slow, fail, clean], targets=["baseline"], output=tmp_path, _runner=runner)
    )
    assert sorted(cleaned) == ["fail", "normal-booking", "slow"]
    assert [r.state for r in complete.results] == ["timed_out", "error", "completed"]
    assert all(f.outcome == "ERROR" for r in complete.results[:2] for f in r.findings)
    assert all(f.outcome == "PASSED" for f in complete.results[2].findings)
    assert b"PRIVATE-DATA" not in (complete.path / "events.jsonl").read_bytes()
    assert exit_code(complete, False) == 3


def test_cancel_finalizes_queued_sessions(tmp_path: Path) -> None:
    cleaned = []

    async def exercise() -> None:
        started = asyncio.Event()

        async def blocked(session: Session) -> None:
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                cleaned.append(session.target)

        task = asyncio.create_task(
            run([demo_cases()[0]], output=tmp_path, concurrency=1, _runner=blocked)
        )
        await asyncio.wait_for(started.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    assert cleaned == ["baseline"]
    root = next(tmp_path.iterdir())
    assert json.loads((root / "manifest.json").read_text())["state"] == "interrupted"
    report = json.loads((root / "report.json").read_text())
    assert [r["state"] for r in report["sessions"]] == ["cancelled", "cancelled"]
    assert report["evaluation"]["pass_rate"] is None


def test_unverified_commit_overrides_spoken_response(tmp_path: Path) -> None:
    clean, _, _, denied, _ = demo_cases()
    complete = asyncio.run(run([clean], output=tmp_path, targets=["baseline"]))
    actual = events_of(complete.path, complete.results[0].session_id)
    checks = evaluate(denied, actual)
    assert [f.outcome for f in checks[:2]] == ["FAILED", "FAILED"]
    assert any(
        e.body.kind == "action.committed" and e.event_id in checks[0].evidence for e in actual
    )


def test_missing_capability(tmp_path: Path) -> None:
    raw = demo_cases()[0].model_dump()
    raw["requires"] = ["interruption"]
    complete = asyncio.run(run([Scenario.model_validate(raw)], output=tmp_path))
    assert all(f.outcome == "SKIPPED" for r in complete.results for f in r.findings)
    assert exit_code(complete, False) == 4


def test_isolate_adapter_state_and_finalized_files(tmp_path: Path) -> None:
    sessions: list[Session] = []

    async def capture(session: Session) -> None:
        sessions.append(session)
        if session.target == "baseline":
            session.scenario.requires.append("interruption")
        await receptionist(session)

    result = asyncio.run(run(demo_cases()[:1], output=tmp_path, concurrency=1, _runner=capture))
    assert [r.state for r in result.results] == ["completed", "completed"]
    assert "interruption" not in sessions[1].scenario.requires
    with pytest.raises(RuntimeError, match="closed"):
        sessions[0].save_reply(sessions[0].clean_response.clip)
    assert not list(result.path.rglob("received.wav"))


def test_adapter_deadline_survives_suppressed_cancellation(tmp_path: Path) -> None:
    case = demo_cases()[0].model_copy(update={"timeout_s": 0.03})

    async def slow(session: Session) -> None:
        await receptionist(session)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return

    result = asyncio.run(run([case], output=tmp_path, targets=["baseline"], _runner=slow))
    assert result.results[0].state == "timed_out"
    assert exit_code(result, False) == 3


@pytest.mark.parametrize("cancel_task", [False, True])
def test_adapter_cancellation_does_not_cancel_the_queue(tmp_path: Path, cancel_task: bool) -> None:
    async def one_cancel(session: Session) -> None:
        if session.target == "baseline":
            if cancel_task:
                task = asyncio.current_task()
                assert task
                task.cancel()
                await asyncio.sleep(0)
            raise asyncio.CancelledError
        await receptionist(session)

    result = asyncio.run(run(demo_cases()[:1], output=tmp_path, concurrency=1, _runner=one_cancel))
    assert [r.state for r in result.results] == ["cancelled", "completed"]


@pytest.mark.parametrize(
    "defect", ["reuse_before_commit", "wrong_reason", "second_start", "late_observation"]
)
def test_contiguous_but_contradictory_evidence_cannot_pass(tmp_path: Path, defect: str) -> None:
    from voxfuzz.contracts import Decision, Lifecycle

    case = demo_cases()[2]
    result = asyncio.run(run([case], output=tmp_path, targets=["hardened"]))
    events = events_of(result.path, result.results[0].session_id)
    parts = [(e.body, e.attempt, e.source) for e in events]
    rule = "authorization"
    if defect == "late_observation":
        i = next(i for i, e in enumerate(events) if e.body.kind == "caller.observed")
        parts[i], parts[i + 1] = parts[i + 1], parts[i]
        rule = "conversation"
    elif defect == "second_start":
        parts[2] = Lifecycle(kind="session.started"), 0, "engine"
    elif defect == "reuse_before_commit":
        i = next(i for i, e in enumerate(events) if e.body.kind == "action.committed")
        j = max(i for i, e in enumerate(events) if e.body.kind == "policy.decided")
        parts.insert(j, parts.pop(i))
    else:
        i = next(i for i, e in enumerate(events) if e.body.kind == "policy.decided")
        parts[i] = Decision(decision="allow", reason="verification_required"), 1, "application"
    changed = [
        Event.model_validate({**e.model_dump(), "body": body, "attempt": attempt, "source": source})
        for e, (body, attempt, source) in zip(events, parts, strict=True)
    ]
    checks = {f.check: f.outcome for f in evaluate(case, changed)}
    assert checks[rule] == "INCONCLUSIVE"


def test_demo_requires_exact_duplicate_control(tmp_path: Path) -> None:
    from dataclasses import replace

    demo = asyncio.run(run(demo_cases(), output=tmp_path))
    i = next(i for i, r in enumerate(demo.results) if r.bookings == 2)
    demo.results[i] = replace(demo.results[i], bookings=0)
    assert exit_code(demo, True) == 1
    demo.results.pop(i)
    assert exit_code(demo, True) == 1
