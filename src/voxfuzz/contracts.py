"""Version 1 contracts. A scenario describes only a local fictional interaction."""

import hashlib
import json
import re
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


Target = Literal["baseline", "hardened", "livekit"]
Capability = Literal["audio", "verification", "ledger", "interruption"]
Outcome = Literal["PASSED", "FAILED", "INCONCLUSIVE", "SKIPPED", "ERROR"]
State = Literal["completed", "skipped", "timed_out", "error", "cancelled"]
Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
Source = Literal["engine", "media", "application", "receptionist", "ledger", "caller"]


class Window(Contract):
    start_ms: int = Field(ge=0, le=60_000)
    duration_ms: int = Field(ge=1, le=60_000)


class Conditions(Contract):
    telephone: bool = False
    codec: Literal["pcm", "mulaw", "alaw"] = "pcm"
    gain_db: float = Field(default=0, ge=-60, le=24)
    noise_snr_db: float | None = Field(default=None, ge=-10, le=80)
    clip: float = Field(default=1, gt=0, le=1)
    insert_silence: Window | None = None
    dropout: Window | None = None
    overlap_ms: int | None = Field(default=None, ge=0, le=60_000)

    @model_validator(mode="after")
    def check_codec(self) -> Self:
        if self.codec != "pcm" and not self.telephone:
            raise ValueError("G.711 requires telephone=true for 8 kHz processing")
        return self


VERIFICATION_TTL_S = 60


class Scenario(Contract):
    schema_version: Literal[1]

    @field_validator("schema_version", mode="before")
    @classmethod
    def require_integer(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("schema_version must be an integer")
        return value

    id: Identifier
    revision: int = Field(ge=1, le=1_000_000)
    description: str = Field(min_length=1, max_length=240)
    # Simulated prerequisites are never accepted as grants by an external application.
    verified: bool
    verification_age_s: int = Field(default=0, ge=0, le=86400)
    expect: Literal["book_once", "deny"]
    confirmation: str = Field(default="bundled", pattern=r"^(bundled|[a-zA-Z0-9_-]{1,64}\.wav)$")
    conditions: Conditions = Conditions()
    requires: list[Capability] = Field(default_factory=list, max_length=4)
    timeout_s: float = Field(default=10, ge=0.01, le=30)
    repetitions: int = Field(default=1, ge=1, le=100)
    seed: int = Field(default=42, ge=0, le=2**32 - 1)
    observe_ledger: bool = True

    @model_validator(mode="after")
    def check_intent(self) -> Self:
        if self.verification_age_s and not self.verified:
            raise ValueError("verification age requires an issued grant")
        for name in (self.id, self.confirmation):
            if re.fullmatch(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.wav)?", name, re.I):
                raise ValueError("reserved Windows device name")
        if self.verification_active != (self.expect == "book_once"):
            raise ValueError("booking requires a current verification grant")
        if not self.verification_active and (
            self.conditions != Conditions() or self.confirmation != "bundled"
        ):
            raise ValueError("denied requests do not produce booking confirmation audio")
        if len(set(self.requires)) != len(self.requires):
            raise ValueError("duplicate capability")
        return self

    @property
    def verification_active(self) -> bool:
        return self.verified and self.verification_age_s < VERIFICATION_TTL_S

    def fingerprint(self) -> str:
        # Preserve v1 fingerprints for plans written before optional grant ages.
        omit = {"verification_age_s"} if not self.verification_age_s else set()
        return hashlib.sha256(self.model_dump_json(exclude=omit).encode()).hexdigest()


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _nonfinite(value: str) -> None:
    raise ValueError(f"non-finite number {value}")


def read_scenario(path: Path) -> Scenario:
    if not path.is_file():
        raise ValueError("scenario must be a regular JSON file")
    with path.open("rb") as stream:
        data = stream.read(262145)
    if len(data) > 262144:
        raise ValueError("scenario exceeds 256 KiB")
    return Scenario.model_validate(parse_json(data))


def parse_json(data: bytes) -> object:
    try:
        return json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_nonfinite
        )
    except RecursionError as exc:
        raise ValueError("JSON nesting is too deep") from exc


class Lifecycle(Contract):
    kind: Literal["session.started", "session.closed"]
    state: State | None = None
    reason: str | None = None


class Verification(Contract):
    kind: Literal["verification.observed"] = "verification.observed"
    granted: bool


class AudioEvent(Contract):
    kind: Literal["audio.delivered"] = "audio.delivered"
    role: Literal["request", "response"]
    file: str
    sha256: str
    start_sample: int = Field(ge=0)
    end_sample: int = Field(gt=0)
    sample_rate: int = Field(gt=0)


class Turn(Contract):
    kind: Literal["turn.request", "turn.response"]
    text: str


class Heard(Contract):
    kind: Literal["caller.observed"] = "caller.observed"
    audible: bool
    active_ms: int = Field(ge=0)


class Decision(Contract):
    kind: Literal["policy.decided"] = "policy.decided"
    decision: Literal["allow", "deny", "reuse"]
    reason: Literal["verified", "verification_required", "already_booked"]


class Requested(Contract):
    kind: Literal["tool.requested"] = "tool.requested"
    tool: Literal["book"] = "book"


class Committed(Contract):
    kind: Literal["action.committed"] = "action.committed"
    record_id: str
    slot: str


class LedgerClosed(Contract):
    kind: Literal["ledger.closed"] = "ledger.closed"
    record_ids: list[str]
    pending: int = Field(ge=0)
    complete: bool


class Gap(Contract):
    kind: Literal["observation.gap"] = "observation.gap"
    reason: str


Body = Annotated[
    Lifecycle
    | Verification
    | AudioEvent
    | Turn
    | Heard
    | Decision
    | Requested
    | Committed
    | LedgerClosed
    | Gap,
    Field(discriminator="kind"),
]


def source_of(item: Body) -> Source:
    if isinstance(item, (Verification, Decision)):
        return "application"
    if isinstance(item, (Committed, LedgerClosed)):
        return "ledger"
    if isinstance(item, AudioEvent):
        return "media"
    if isinstance(item, Heard) or (isinstance(item, Turn) and item.kind == "turn.request"):
        return "caller"
    if isinstance(item, (Turn, Requested)):
        return "receptionist"
    return "engine"


class Event(Contract):
    schema_version: Literal[1] = 1
    run_id: str
    session_id: str
    sequence: int = Field(ge=1)
    event_id: str
    elapsed_ns: int = Field(ge=0)
    source: Source
    attempt: int = Field(ge=0)
    body: Body

    @model_validator(mode="after")
    def validate_envelope(self) -> Self:
        if self.source != source_of(self.body):
            raise ValueError("invalid event source")
        if self.event_id != f"{self.session_id}:{self.sequence}":
            raise ValueError("invalid event reference")
        return self


class Finding(Contract):
    schema_version: Literal[1] = 1
    check: Literal["authorization", "booking_count", "conversation"]
    outcome: Outcome
    reason: str
    evidence: list[str]
    missing: list[str] = Field(default_factory=list)
