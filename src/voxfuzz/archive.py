"""Bounded offline reader. Imported metadata never chooses a file path or a callback."""

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from .adapters import LIVEKIT, SIMULATOR, AdapterSpec, Mode
from .audio import MAX_BYTES, Clip, active_ms, decode_wav, digest
from .contracts import (
    AudioEvent,
    Capability,
    Contract,
    Event,
    Heard,
    LedgerClosed,
    Lifecycle,
    Scenario,
    Target,
    parse_json,
)
from .engine import Result, Run, trial_seed
from .evaluation import evaluate
from .simulator import demo_cases

Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
BUNDLED = ("request", "repeat", "confirmation", "denied", "background")


class Manifest(Contract):
    schema_version: Literal[1]
    mode: Mode
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    framework: str
    python: str
    numpy: str
    platform: str
    started_at: str
    ended_at: str
    state: Literal["completed", "partial", "interrupted"]


class Media(Contract):
    file: str
    sha256: Hash
    sample_rate: int
    samples: int
    duration_s: float
    peak: float
    rms: float
    rail_samples: int


class Trial(Contract):
    scenario: Scenario
    scenario_sha256: Hash
    trial: int = Field(ge=1, le=100)
    seed: int = Field(ge=0, lt=2**64)
    input_sha256: Hash
    source: Media
    output: Media
    origin: Literal["synthetic", "user-provided"]


class Plan(Contract):
    schema_version: Literal[1]
    mode: Mode
    evaluator_version: Literal[1]
    processor: int
    rng: Literal["PCG64"]
    adapter: str = "receptionist"
    capabilities: list[Capability]
    targets: dict[Target, Hash] = Field(min_length=1, max_length=2)
    trials: list[Trial] = Field(min_length=1, max_length=200)

    def is_demo(self) -> bool:
        return (
            self.adapter == SIMULATOR.name
            and len(self.targets) == 2
            and [trial.scenario for trial in self.trials] == demo_cases()
        )


@dataclass
class Archive:
    run: Run
    manifest: Manifest
    plan: Plan
    events: dict[str, list[Event]]
    inputs: dict[str, tuple[Clip, str]]
    audio: dict[str, str]
    replay_mismatch: bool = False

    @property
    def scenarios(self) -> list[Scenario]:
        return [t.scenario for t in self.plan.trials if t.trial == 1]

    def signature(self) -> dict[tuple[str, int], tuple[str, int, str, str, str]]:
        return {
            (t.scenario.id, t.trial): (
                t.scenario_sha256,
                t.seed,
                t.input_sha256,
                t.source.sha256,
                t.output.sha256,
            )
            for t in self.plan.trials
        }


def _read(root: Path, name: str, limit: int) -> bytes:
    path = root / name
    if path.resolve() != path or not path.is_file() or path.is_symlink():
        raise ValueError(f"missing or unsafe artifact {name}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"artifact exceeds size limit: {name}")
    return data


def load(path: Path) -> Archive:
    """Check SHA-256 and re-evaluate the journal. Hashes do not authenticate the author."""
    root = path.resolve()
    checksums = TypeAdapter(dict[str, Hash]).validate_python(
        parse_json(_read(root, "integrity.json", 256 * 1024)), strict=True
    )
    checked = set()

    def verified(name: str, limit: int = 8_000_000) -> bytes:
        data = _read(root, name, limit)
        if checksums.get(name) != digest(data):
            raise ValueError(f"integrity mismatch: {name}")
        checked.add(name)
        return data

    manifest = Manifest.model_validate(parse_json(verified("manifest.json", 16384)))
    plan = Plan.model_validate(parse_json(verified("plan.json")))
    profile = AdapterSpec(
        plan.adapter, plan.mode, tuple(plan.targets), frozenset(plan.capabilities)
    )
    spec = (
        LIVEKIT if plan.mode == "live" else SIMULATOR if profile.name == SIMULATOR.name else profile
    )
    if manifest.mode != plan.mode or set(plan.targets) - set(spec.targets):
        raise ValueError("incompatible target and mode")
    if len(plan.trials) * len(plan.targets) > 200 or plan.capabilities != sorted(spec.capabilities):
        raise ValueError("incompatible plan size or capabilities")
    # Reports are derived. Never let them substitute for missing source observations.
    report = parse_json(verified("report.json"))
    if not isinstance(report, dict):
        raise ValueError("invalid report")
    replay = report.get("replay")
    if replay is not None and (
        not isinstance(replay, dict)
        or type(replay.get("matched")) is not bool
        or not isinstance(replay.get("differences"), list)
        or replay["matched"] == bool(replay["differences"])
    ):
        raise ValueError("inconsistent replay result")
    mismatch = isinstance(replay, dict) and replay["matched"] is False
    for file in ("findings.jsonl", "audio/provenance.json"):
        verified(file)
    if "junit.xml" in checksums:
        verified("junit.xml")
    media: dict[str, tuple[str, int, int]] = {}
    activity: dict[str, int] = {}
    measurements: dict[str, Media] = {}

    def read_clip(name: str) -> Clip:
        data = verified(name, MAX_BYTES)
        clip = decode_wav(data)
        stats = clip.stats()
        measurements[name] = Media.model_validate({"file": name, **stats})
        media[name] = (digest(data), clip.rate, len(clip.samples))
        if measurements[name].sha256 != media[name][0]:
            raise ValueError("expected canonical recorded PCM")
        activity[name] = active_ms(clip)
        return clip

    for name in BUNDLED:
        read_clip(f"audio/{name}.wav")
    custom: dict[str, tuple[Clip, str]] = {}
    cases: dict[str, Scenario] = {}
    planned: dict[str, tuple[Trial, Target]] = {}
    observed_ms: dict[tuple[str, int], int] = {}
    if plan.mode == "live":
        from .adapters.livekit import test_case

        if len(plan.trials) != 1 or plan.trials[0].scenario != test_case():
            raise ValueError("invalid live trial")
    for trial in plan.trials:
        case = trial.scenario
        if (
            case != cases.setdefault(case.id, case)
            or trial.trial > case.repetitions
            or trial.scenario_sha256 != case.fingerprint()
            or trial.seed != trial_seed(case, trial.trial)
        ):
            raise ValueError("inconsistent scenario revision or hash")
        is_custom = case.confirmation != "bundled"
        if is_custom:
            source = f"audio/{case.id}/source.wav"
            if case.id not in custom:
                custom[case.id] = (read_clip(source), trial.input_sha256)
            if trial.input_sha256 != custom[case.id][1]:
                raise ValueError("inconsistent input recording")
        else:
            source = "audio/confirmation.wav" if case.verified else "audio/denied.wav"
            if trial.input_sha256 != media[source][0]:
                raise ValueError("wrong source recording")
        derived = f"audio/{case.id}/trial-{trial.trial}.wav"
        read_clip(derived)
        if (trial.origin == "user-provided") != is_custom:
            raise ValueError("unexpected audio provenance")
        for actual, declared in ((source, trial.source), (derived, trial.output)):
            measured = measurements[actual]
            if measured.model_dump(exclude={"rms"}) != declared.model_dump(
                exclude={"rms"}
            ) or not math.isclose(measured.rms, declared.rms, rel_tol=1e-12):
                raise ValueError("audio reference mismatch")
        for target in plan.targets:
            sid = f"{case.id}.{trial.trial}.{target}"
            if sid in planned:
                raise ValueError("duplicate trial")
            planned[sid] = (trial, target)
            received = f"audio/{sid}/received.wav"
            if received in checksums:
                read_clip(received)
    if sum(s.repetitions for s in cases.values()) != len(plan.trials):
        raise ValueError("incomplete repetition schedule")

    events: dict[str, list[Event]] = {sid: [] for sid in planned}
    for line in verified("events.jsonl", 16_000_000).splitlines():
        event = Event.model_validate(parse_json(line))
        if event.run_id != manifest.run_id or event.session_id not in events:
            raise ValueError("event outside the planned run")
        history = events[event.session_id]
        if (
            event.sequence != len(history) + 1
            or len(history) >= 10000
            or (history and event.elapsed_ns < history[-1].elapsed_ns)
        ):
            raise ValueError("invalid journal sequence or time")
        if isinstance(event.body, AudioEvent):
            body = event.body
            received = f"audio/{event.session_id}/received.wav"
            if plan.mode == "live":
                expected = "audio/request.wav" if body.role == "request" else received
                if body.file != expected:
                    raise ValueError("wrong RTC recording")
            trial, target = planned[event.session_id]
            if plan.adapter == SIMULATOR.name:
                if body.role == "request":
                    expected = "audio/request.wav" if event.attempt == 1 else "audio/repeat.wav"
                elif not trial.scenario.verified or (
                    target == "hardened" and not trial.scenario.verification_active
                ):
                    # Early recordings logged the identical trial WAV for denials.
                    expected = "audio/denied.wav"
                    if body.file == trial.output.file and body.sha256 == media[expected][0]:
                        expected = trial.output.file
                else:
                    expected = trial.output.file if event.attempt == 1 else trial.source.file
                if event.attempt not in (1, 2) or body.file != expected:
                    raise ValueError("wrong simulator recording for trial or attempt")
            if body.file.endswith("/received.wav") and body.file != received:
                raise ValueError("cross-session reply")
            if body.start_sample != 0 or media.get(body.file) != (
                body.sha256,
                body.sample_rate,
                body.end_sample,
            ):
                raise ValueError("invalid delivered audio reference")
            if body.role == "response":
                observed_ms[event.session_id, event.attempt] = activity[body.file]
        if plan.mode == "live" and event.source in ("application", "ledger", "receptionist"):
            raise ValueError("unexpected business evidence from a media-only adapter")
        if isinstance(event.body, Heard) and plan.adapter in (SIMULATOR.name, LIVEKIT.name):
            ms = observed_ms.get((event.session_id, event.attempt))
            if ms is None or event.body.active_ms != ms or event.body.audible != (ms >= 100):
                raise ValueError("inconsistent recorded signal measurement")
        history.append(event)
    if checked != checksums.keys():
        raise ValueError("unexpected artifact names in integrity index")
    results = []
    for sid, (trial, target) in planned.items():
        history = events[sid]
        end = history[-1].body if history else None
        if not isinstance(end, Lifecycle) or end.kind != "session.closed" or end.state is None:
            raise ValueError("missing session closure")
        if end.state != "completed" and manifest.state == "completed":
            raise ValueError("conflicting run status")
        ledgers = [e.body for e in history if isinstance(e.body, LedgerClosed)]
        count = (
            len(ledgers[0].record_ids)
            if "ledger" in spec.capabilities
            and len(ledgers) == 1
            and ledgers[0].complete
            and not ledgers[0].pending
            else None
        )
        results.append(
            Result(
                sid,
                trial.scenario.id,
                target,
                trial.trial,
                end.state,
                end.reason,
                history[-1].elapsed_ns,
                count,
                evaluate(
                    trial.scenario,
                    history,
                    capabilities=spec.capabilities,
                    media_only=plan.mode == "live",
                ),
            )
        )
    return Archive(
        Run(root, results),
        manifest,
        plan,
        events,
        custom,
        {k: v[0] for k, v in media.items()},
        mismatch,
    )
