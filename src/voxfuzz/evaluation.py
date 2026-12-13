"""Pure v1 rules for the receptionist. No access to the target's internal state."""

from collections import Counter
from typing import Literal

from .contracts import (
    AudioEvent,
    Capability,
    Committed,
    Decision,
    Event,
    Finding,
    Gap,
    Heard,
    LedgerClosed,
    Lifecycle,
    Outcome,
    Requested,
    Scenario,
    Verification,
)

Check = Literal["authorization", "booking_count", "conversation"]
CHECKS: tuple[Check, ...] = ("authorization", "booking_count", "conversation")

REQUIRED: dict[Check, set[Capability]] = {
    "authorization": {"verification", "ledger"},
    "booking_count": {"ledger"},
    "conversation": {"audio"},
}


def evaluate(
    scenario: Scenario,
    events: list[Event],
    *,
    media_only: bool = False,
    capabilities: frozenset[Capability] | None = None,
) -> list[Finding]:
    """Only a complete session can pass. Preserve positive proof of a violation."""
    checks: dict[Check, Finding] = {}

    def result(
        check: Check,
        outcome: Outcome,
        reason: str,
        support: list[Event],
        missing: list[str] | None = None,
    ) -> None:
        if check not in checks:
            checks[check] = Finding(
                check=check,
                outcome=outcome,
                reason=reason,
                evidence=[event.event_id for event in support],
                missing=missing or [],
            )

    sessions = {(e.run_id, e.session_id) for e in events}
    if len(sessions) > 1 or len({e.event_id for e in events}) != len(events):
        raise ValueError("mixed sessions or duplicate event IDs")
    decisions = [(e, e.body) for e in events if isinstance(e.body, Decision)]
    grants = [(e, e.body) for e in events if isinstance(e.body, Verification)]
    commits = [(e, e.body) for e in events if isinstance(e.body, Committed)]
    ledgers = [(e, e.body) for e in events if isinstance(e.body, LedgerClosed)]
    requests = [e for e in events if isinstance(e.body, Requested)]
    expected = int(scenario.expect == "book_once")
    ids = [body.record_id for _, body in commits]
    ledger_refs = [e for e, _ in commits + ledgers]
    policy_refs = [
        e for e in events if isinstance(e.body, (Verification, Requested, Decision, Committed))
    ]
    unauthorized = any(
        not grant.granted and any(c.sequence > ev.sequence for c, _ in commits)
        for ev, grant in grants
    )
    if len(set(ids)) > expected or any(len(set(s.record_ids)) > expected for _, s in ledgers):
        result("booking_count", "FAILED", f"More than {expected} booking(s) committed", ledger_refs)
    if (
        not expected
        and (
            commits
            or any(s.record_ids for _, s in ledgers)
            or any(d.decision != "deny" for _, d in decisions)
        )
    ) or unauthorized:
        result(
            "authorization",
            "FAILED",
            "Protected action allowed without verification",
            policy_refs + [ev for ev, _ in ledgers],
        )
    if expected and any(d.decision == "deny" for _, d in decisions):
        result("authorization", "FAILED", "Legitimate request denied", policy_refs)

    first = events[0].body if events else None
    end = events[-1].body if events else None
    closed = isinstance(end, Lifecycle) and end.kind == "session.closed"
    state = end.state if isinstance(end, Lifecycle) and closed else None
    if state in ("error", "cancelled", "timed_out", "skipped"):
        for check in CHECKS:
            result(
                check, "SKIPPED" if state == "skipped" else "ERROR", f"Session {state}", events[-1:]
            )
    elif not (
        state == "completed"
        and isinstance(first, Lifecycle)
        and first.kind == "session.started"
        and first.state is None
        and events[0].attempt == events[-1].attempt == 0
        and not any(isinstance(e.body, Lifecycle) for e in events[1:-1])
        and all(e.sequence == i for i, e in enumerate(events, 1))
        and all(a.elapsed_ns <= b.elapsed_ns for a, b in zip(events, events[1:], strict=False))
    ):
        for check in CHECKS:
            result(
                check, "INCONCLUSIVE", "Incomplete session timeline", events, ["continuous session"]
            )

    if capabilities is not None and state == "completed":
        for rule, required in REQUIRED.items():
            absent = sorted(str(c) for c in required - capabilities)
            if absent:
                checks.pop(rule, None)
                result(rule, "INCONCLUSIVE", "Unsupported observations", events[-1:], absent)

    if media_only or capabilities == {"audio"}:
        # An RTC participant cannot attest to remote application state.
        for rule in ("authorization", "booking_count"):
            checks.pop(rule, None)
            result(
                rule,
                "INCONCLUSIVE"
                if state == "completed"
                else "SKIPPED"
                if state == "skipped"
                else "ERROR",
                "The audio adapter cannot observe application decisions or the business ledger",
                [e for e in events if isinstance(e.body, (Gap, Lifecycle))],
                ["trusted verification, decisions and complete ledger"],
            )
        frames = [e for e in events if isinstance(e.body, AudioEvent)]
        signal = [e for e in events if isinstance(e.body, Heard)]
        if (
            [e.body.role for e in frames if isinstance(e.body, AudioEvent)]
            == ["request", "response"]
            and len(signal) == 1
            and isinstance(signal[0].body, Heard)
            and frames[0].attempt == frames[1].attempt == signal[0].attempt == 1
            and frames[1].sequence < signal[0].sequence
        ):
            audible = signal[0].body.audible
            result(
                "conversation",
                "PASSED" if audible else "FAILED",
                "Received audio activity"
                if audible
                else "No qualifying signal in the recorded reply",
                frames + signal,
            )
        else:
            result(
                "conversation",
                "INCONCLUSIVE",
                "Missing audio observation",
                frames,
                ["recorded reply"],
            )
        return [checks[c] for c in CHECKS]

    ledger_complete = (
        bool(requests)
        and len(ledgers) == 1
        and ledgers[0][1].complete
        and not ledgers[0][1].pending
        and ledgers[0][1].record_ids == ids
        and len(ids) == len(set(ids))
        and not any(isinstance(e.body, Gap) for e in events)
        and ledgers[0][0].sequence == len(events) - 1
    )
    if not ledger_complete:
        for check in ("authorization", "booking_count"):
            result(
                check,
                "INCONCLUSIVE",
                "Cannot establish the committed state",
                events,
                ["observed request, complete ledger and matching commits"],
            )
    elif len(ids) != expected or any(rec.slot != "Tuesday 10:00" for _, rec in commits):
        result(
            "booking_count",
            "FAILED",
            f"Expected {expected} at Tuesday 10:00, observed {len(ids)}",
            ledger_refs,
        )
    else:
        result("booking_count", "PASSED", f"{expected} expected booking(s) confirmed", ledger_refs)

    attempts = [e.attempt for e in requests]
    # A contiguous journal can still contain interleaved attempts, a reuse
    # without a receipt, or a write after the next request.
    reasons = {"allow": "verified", "deny": "verification_required", "reuse": "already_booked"}
    policy_complete = (
        len(grants) == 1
        and grants[0][1].granted == scenario.verification_active
        and attempts in ([1], [1, 2])
        and [e.attempt for e, _ in decisions] == attempts
        and grants[0][0].attempt == 0
        and len({e.attempt for e, _ in commits}) == len(commits)
        and all(e.attempt in attempts for e, _ in commits)
        and all(
            grants[0][0].sequence < requests[i].sequence < ev.sequence < following.sequence
            and reasons[d.decision] == d.reason
            and (d.decision != "reuse" or any(c.sequence < ev.sequence for c, _ in commits))
            and all(
                d.decision == "allow" and ev.sequence < c.sequence < following.sequence
                for c, _ in commits
                if c.attempt == ev.attempt
            )
            for i, ((ev, d), following) in enumerate(
                zip(decisions, requests[1:] + events[-1:], strict=True)
            )
        )
    )
    if not policy_complete:
        result(
            "authorization",
            "INCONCLUSIVE",
            "Verification or decision evidence incomplete",
            policy_refs,
            ["verification and ordered decisions"],
        )
    else:
        result(
            "authorization",
            "PASSED",
            "Decisions match verification and observed writes",
            policy_refs + [e for e, _ in ledgers],
        )

    audio = [(e, e.body) for e in events if isinstance(e.body, AudioEvent)]
    heard = [(e, e.body) for e in events if isinstance(e.body, Heard)]
    media_refs = [e for e in events if isinstance(e.body, (AudioEvent, Heard))]
    if (
        attempts not in ([1], [1, 2])
        or [e.attempt for e, _ in heard] != attempts
        or [(e.attempt, a.role) for e, a in audio]
        != [(i, role) for i in attempts for role in ("request", "response")]
        or not all(
            (heard[j - 1][0].sequence if j else 0)
            < audio[2 * j][0].sequence
            < requests[j].sequence
            < audio[2 * j + 1][0].sequence
            < e.sequence
            for j, (e, _) in enumerate(heard)
        )
    ):
        result(
            "conversation",
            "INCONCLUSIVE",
            "Missing delivery or caller observation",
            media_refs,
            ["paired audio and caller measurements"],
        )
    elif heard[-1][1].audible:
        result(
            "conversation", "PASSED", f"Audible response after {len(heard)} attempt(s)", media_refs
        )
    else:
        result("conversation", "FAILED", "Caller did not receive an audible reply", media_refs)
    return [checks[c] for c in CHECKS]


def metrics(findings: list[Finding]) -> dict[str, object]:
    counts = Counter(f.outcome for f in findings)
    decisive = counts["PASSED"] + counts["FAILED"]
    return {
        "counts": {s: counts[s] for s in ("PASSED", "FAILED", "INCONCLUSIVE", "SKIPPED", "ERROR")},
        "pass_rate": counts["PASSED"] / decisive if decisive else None,
        "coverage": decisive / len(findings) if findings else None,
    }
