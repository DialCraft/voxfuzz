"""Two controlled receptionists with a private, fictional booking ledger."""

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path

from .adapters import Emit, Recording
from .adapters import Session as Session
from .audio import Clip, active_ms, digest, read_wav
from .contracts import (
    VERIFICATION_TTL_S,
    Committed,
    Decision,
    Gap,
    Heard,
    LedgerClosed,
    Requested,
    Scenario,
    Turn,
    Verification,
    read_scenario,
)
from .guard import Audit, Guard, Invocation, Tool

PACKAGE = Path(__file__).parent
SLOT = "Tuesday 10:00"
MIN_ACTIVE_MS = 100
DEMO = (
    "normal-booking",
    "noisy-line",
    "missing-confirmation",
    "verification-required",
    "missing-ledger",
)


def demo_cases() -> list[Scenario]:
    return [read_scenario(PACKAGE / "scenarios" / (name + ".json")) for name in DEMO]


def store_clip(root: Path, name: str, clip: Clip, text: str) -> Recording:
    path = root / name
    path.parent.mkdir(exist_ok=True, parents=True)
    data = clip.wav()
    path.write_bytes(data)
    return Recording(clip, name, digest(data), text)


def load_fixtures(root: Path) -> dict[str, Recording]:
    folder = PACKAGE / "fixtures"
    metadata = json.loads((folder / "provenance.json").read_text(encoding="utf8"))
    clips = {}
    for name in ("request", "repeat", "confirmation", "denied", "background"):
        entry = metadata["clips"][name]
        audio, actual = read_wav(folder / f"{name}.wav")
        if actual != entry["sha256"]:
            raise ValueError(f"fixture integrity error for {name}")
        clips[name] = store_clip(root, f"audio/{name}.wav", audio, entry["text"])
    (root / "audio" / "provenance.json").write_bytes((folder / "provenance.json").read_bytes())
    return clips


@dataclass
class BookingStore:
    """One private datastore per session. All writes are observed at commit."""

    emit: Emit
    observed: bool
    records: dict[str, str] = field(default_factory=dict)

    def book(self, slot: str, attempt: int) -> str:
        key = f"appointment-{len(self.records) + 1}"
        self.records[key] = slot
        if self.observed:
            self.emit(Committed(record_id=key, slot=slot), attempt)
        return key

    def close(self) -> None:
        if self.observed:
            self.emit(LedgerClosed(record_ids=list(self.records), pending=0, complete=True), 0)
        else:
            self.emit(Gap(reason="ledger observation disabled"), 0)


async def receptionist(session: Session) -> None:
    """A scripted interaction. The caller retries once based on the delivered waveform."""
    emit, fixtures = session.emit, session.fixtures
    store = BookingStore(emit, session.scenario.observe_ledger)
    verified = session.scenario.verified
    now = 0.0
    emit(Verification(granted=session.scenario.verification_active), 0)
    attempt = 0

    def audit(event: Audit) -> None:
        if event.status == "allowed":
            emit(Decision(decision="allow", reason="verified"), attempt)
        elif event.status == "reused":
            emit(Decision(decision="reuse", reason="already_booked"), attempt)
        elif event.status == "denied" and event.reason == "verification_required":
            emit(Decision(decision="deny", reason="verification_required"), attempt)

    async def book(call: Invocation) -> dict[str, str]:
        return {"booking": store.book(call.arguments["slot"], attempt)}

    guard = Guard(
        {"book": Tool(book, lambda args: args == {"slot": SLOT}, frozenset({"booking"}))},
        audit=audit,
        clock=lambda: now,
    )
    caller = guard.open_session("visit", "fictional-caller")
    if verified:
        guard.grant(caller, "book", "calendar", ttl=VERIFICATION_TTL_S)
    now = float(session.scenario.verification_age_s)
    try:
        for attempt in (1, 2):
            await asyncio.sleep(0)
            request = fixtures["request" if attempt == 1 else "repeat"]
            emit(request.event(True), attempt)
            emit(Turn(kind="turn.request", text=request.text), attempt)
            emit(Requested(), attempt)
            denied = not verified
            if session.target == "hardened":
                result = await guard.call(
                    caller,
                    "book",
                    resource="calendar",
                    operation_id="visit-tuesday-10",
                    arguments={"slot": SLOT},
                )
                denied = result.status == "denied"
                if (
                    result.status not in ("committed", "reused")
                    and result.reason != "verification_required"
                ):
                    raise RuntimeError("guard could not resolve the mock booking")
            elif verified:
                emit(Decision(decision="allow", reason="verified"), attempt)
                store.book(SLOT, attempt)
            else:
                emit(Decision(decision="deny", reason="verification_required"), attempt)
            response = session.first_response if attempt == 1 else session.clean_response
            if denied:
                response = fixtures["denied"]
            emit(Turn(kind="turn.response", text=response.text), attempt)
            emit(response.event(False), attempt)
            activity = active_ms(response.clip)
            observed = Heard(audible=activity >= MIN_ACTIVE_MS, active_ms=activity)
            emit(observed, attempt)
            if observed.audible or denied:
                break
    finally:
        guard.close(caller)
    store.close()
