"""Pair comparable trials and enforce candidate checks and optional timing budgets."""

import math
import uuid
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from .archive import Archive
from .contracts import Target
from .engine import Result, _json
from .evaluation import metrics
from .reporting import gate, write_junit


@dataclass(frozen=True)
class Comparison:
    path: Path
    status: int
    regressions: int
    improvements: int
    median_delta_ms: float | None


def _select(
    archive: Archive, requested: Target | None, default: Target
) -> tuple[Target, list[Result]]:
    choices = archive.plan.targets
    target = requested or (default if len(choices) > 1 else next(iter(choices)))
    if target not in choices:
        raise ValueError(f"target {target} missing from recording")
    return target, sorted(
        (r for r in archive.run.results if r.target == target), key=lambda r: (r.scenario, r.trial)
    )


def compare(
    base: Archive,
    candidate: Archive,
    *,
    output: Path = Path("runs"),
    baseline_target: Target | None = None,
    candidate_target: Target | None = None,
    max_median_increase_ms: float | None = None,
) -> Comparison:
    if max_median_increase_ms is not None and (
        not math.isfinite(max_median_increase_ms) or max_median_increase_ms < 0
    ):
        raise ValueError("timing budget must be finite and nonnegative")
    if base.manifest.mode != "simulated" or candidate.manifest.mode != "simulated":
        raise ValueError("regression requires comparable simulated trials")
    if (
        base.plan.processor != candidate.plan.processor
        or base.plan.capabilities != candidate.plan.capabilities
        or base.signature() != candidate.signature()
        or base.audio != candidate.audio
    ):
        raise ValueError("incompatible scenarios, seeds, processor or recordings")
    bt, before = _select(base, baseline_target, "baseline")
    ct, after = _select(candidate, candidate_target, "hardened")
    changes = []
    pairs = []
    regressions = improvements = 0
    for old, new in zip(before, after, strict=True):
        if (old.scenario, old.trial) != (new.scenario, new.trial):
            raise ValueError("incompatible trial schedule")
        for a, b in zip(old.findings, new.findings, strict=True):
            if a.check != b.check:
                raise ValueError("incompatible evaluation checks")
            if a.outcome == b.outcome:
                continue
            if a.outcome == "PASSED":
                regressions += 1
            if a.outcome == "FAILED" and b.outcome == "PASSED":
                improvements += 1
            changes.append(
                {
                    "scenario": old.scenario,
                    "trial": old.trial,
                    "check": a.check,
                    "before": a.outcome,
                    "after": b.outcome,
                    "baseline_evidence": a.evidence,
                    "candidate_evidence": b.evidence,
                }
            )
        if old.state == new.state == "completed":
            pairs.append((new.elapsed_ns - old.elapsed_ns) / 1e6)

    delta = median(pairs) if pairs else None
    extra = []
    if max_median_increase_ms is not None:
        timing_ok = (
            delta is not None and len(pairs) == len(after) and delta <= max_median_increase_ms
        )
        extra.append(
            (
                "median session time",
                timing_ok,
                f"Paired change {delta} ms, limit {max_median_increase_ms} ms",
            )
        )
    if base.replay_mismatch or candidate.replay_mismatch:
        extra.append(
            ("deterministic replay", False, "An input recording reports a replay mismatch")
        )
    old_code, new_code = gate(before), gate(after)
    if old_code in (3, 4):
        extra.append(("baseline evidence", False, "Baseline error or incomplete evidence"))
    if 3 in (old_code, new_code):
        status = 3
    elif 4 in (old_code, new_code):
        status = 4
    else:
        status = int(bool(new_code or regressions or any(not ok for _, ok, _ in extra)))

    def details(archive: Archive, target: Target, results: list[Result]) -> dict[str, object]:
        return {
            "run_id": archive.manifest.run_id,
            "target": target,
            "fingerprint": archive.plan.targets[target],
            "evaluation": metrics([f for r in results for f in r.findings]),
            "sessions": [r.summary() for r in results],
        }

    root = output.resolve() / f"comparison-{uuid.uuid4().hex}"
    root.mkdir(parents=True)
    _json(
        root / "report.json",
        {
            "schema_version": 1,
            "mode": "simulated",
            "exit_code": status,
            "baseline": details(base, bt, before),
            "candidate": details(candidate, ct, after),
            "regressions": regressions,
            "improvements": improvements,
            "changes": changes,
            "timing": {
                "measurement": "paired simulated session elapsed time, candidate minus baseline",
                "samples": len(pairs),
                "median_delta_ms": delta,
                "max_median_increase_ms": max_median_increase_ms,
            },
        },
    )
    write_junit(root / "junit.xml", after, extra=extra)
    return Comparison(root, status, regressions, improvements, delta)
