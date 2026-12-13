"""Public v1 adapter contract. Adapters run inside a bounded, engine-owned session."""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, get_args, runtime_checkable

from ..audio import Clip
from ..contracts import AudioEvent, Body, Capability, Scenario, Target

Mode = Literal["simulated", "live"]
Emit = Callable[[Body, int], None]


@dataclass(frozen=True)
class Recording:
    clip: Clip
    file: str
    sha256: str
    text: str

    def event(self, request: bool) -> AudioEvent:
        return AudioEvent(
            role="request" if request else "response",
            file=self.file,
            sha256=self.sha256,
            start_sample=0,
            end_sample=len(self.clip.samples),
            sample_rate=self.clip.rate,
        )


@dataclass(frozen=True)
class Session:
    scenario: Scenario
    target: Target
    fixtures: Mapping[str, Recording]
    first_response: Recording
    clean_response: Recording
    emit: Emit
    save_reply: Callable[[Clip], Recording]


@dataclass(frozen=True)
class AdapterSpec:
    """v1 audio means request playback and reply capture. Ledger and verification
    describe independent observations from the application, never a transcript.
    """

    name: str
    mode: Mode
    targets: tuple[Target, ...]
    capabilities: frozenset[Capability]
    version: Literal[1] = 1

    def __post_init__(self) -> None:
        if (
            not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", self.name)
            or self.version != 1
            or self.mode not in get_args(Mode)
            or not isinstance(self.targets, tuple)
            or not self.targets
            or len(set(self.targets)) != len(self.targets)
            or not isinstance(self.capabilities, frozenset)
            or not self.capabilities <= set(get_args(Capability))
        ):
            raise ValueError("invalid adapter declaration")
        if self.mode == "live":
            if (
                self.name != "livekit"
                or self.targets != ("livekit",)
                or self.capabilities != {"audio"}
            ):
                raise ValueError("only the LiveKit media profile is supported for live tests")
        elif self.name == "livekit" or set(self.targets) - {"baseline", "hardened"}:
            raise ValueError("invalid simulated adapter targets")


SIMULATOR = AdapterSpec(
    "receptionist",
    "simulated",
    ("baseline", "hardened"),
    frozenset({"audio", "verification", "ledger"}),
)
LIVEKIT = AdapterSpec("livekit", "live", ("livekit",), frozenset({"audio"}))


@runtime_checkable
class VoiceAdapter(Protocol):
    """One execute per session. Close owned resources before returning, including on cancellation."""

    @property
    def spec(self) -> AdapterSpec: ...
    async def execute(self, session: Session) -> None: ...


class SimulatorAdapter:
    spec = SIMULATOR

    async def execute(self, session: Session) -> None:
        from ..simulator import receptionist

        await receptionist(session)
