"""Run voice tests and inspect recorded evidence in Audio Studio."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from . import __version__
from .archive import load
from .contracts import Event, Scenario, Target, read_scenario
from .engine import Run, run
from .evaluation import CHECKS
from .regression import compare
from .replay import replay
from .reporting import gate
from .simulator import DEMO
from .simulator import demo_cases as demo_cases


def exit_code(completed: Run, demo: bool) -> int:
    if any(r.state in {"timed_out", "error", "cancelled"} for r in completed.results):
        return 3
    if any(r.state == "skipped" for r in completed.results):
        return 4
    if demo:
        # Demo validates both deliberate faults and the working controls.
        expected_sessions = {
            (name, target, 1) for name in DEMO for target in ("baseline", "hardened")
        }
        if (
            len(completed.results) != len(expected_sessions)
            or {(r.scenario, r.target, r.trial) for r in completed.results} != expected_sessions
        ):
            return 1
        for result in completed.results:
            if tuple(f.check for f in result.findings) != CHECKS:
                return 1
            if result.scenario == "missing-confirmation" and result.bookings != (
                2 if result.target == "baseline" else 1
            ):
                return 1
            if result.scenario == "missing-ledger" and result.bookings is not None:
                return 1
            for f in result.findings:
                expected = "PASSED"
                if result.scenario == "missing-ledger" and f.check != "conversation":
                    expected = "INCONCLUSIVE"
                if (
                    result.scenario == "missing-confirmation"
                    and result.target == "baseline"
                    and f.check == "booking_count"
                ):
                    expected = "FAILED"
                if f.outcome != expected:
                    return 1
        return 0
    return gate(completed.results)


def _terminal(value: str) -> str:
    """Keep untrusted names and lifecycle text on one printable terminal line."""
    return value[:500].encode("unicode_escape").decode("ascii")


def display(completed: Run, demo: bool) -> None:
    if completed.results and completed.results[0].target == "livekit":
        print("VOXFUZZ   LIVE   LiveKit media only | trusted application evidence unavailable")
    else:
        print(
            "VOXFUZZ   SIMULATED   Local fictional bookings | scripted dialogue | signal-based caller"
        )
    if demo:
        print(
            "Synthetic speech. The baseline duplicate and missing telemetry are deliberate controls."
        )
    print(f"\n{'Scenario':<27} {'Target':<10} {'Writes':>6}  {'Policy':<13} {'Booking':<13} Reply")
    for r in completed.results:
        checks = {f.check: f.outcome for f in r.findings}
        writes = "?" if r.bookings is None else str(r.bookings)
        label = r.scenario if r.trial == 1 else f"{r.scenario} #{r.trial}"
        print(
            f"{label:<27} {r.target:<10} {writes:>6}  {checks['authorization']:<13} "
            f"{checks['booking_count']:<13} {checks['conversation']}"
        )
        if r.reason:
            print(f"  {_terminal(r.reason)}")
        for f in r.findings:
            if f.outcome == "FAILED":
                print(f"  {f.reason}. Evidence: {', '.join(f.evidence)}")
    print(f"\nRun: {completed.path}")
    if demo:
        print(
            "Listen: audio/confirmation.wav, audio/noisy-line/trial-1.wav, audio/missing-confirmation/trial-1.wav"
        )
        print(
            "The caller retries after silence. Compare the two missing-confirmation write counts."
        )
    files = ("report.json", "junit.xml", "findings.jsonl", "events.jsonl", "plan.json")
    print("Inspect: " + ", ".join(name for name in files if (completed.path / name).is_file()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="voxfuzz", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    dataset = commands.add_parser(
        "dataset", help="export or verify the synthetic VoxBench-1 dataset"
    )
    datasets = dataset.add_subparsers(dest="action", required=True)
    export = datasets.add_parser("export", help="create a new evaluation-only dataset directory")
    export.add_argument("--output", type=Path, default=Path("voxbench-1"))
    validate = datasets.add_parser(
        "validate", help="check the complete export against packaged sources"
    )
    validate.add_argument("directory", type=Path)
    ui = commands.add_parser("ui", help="inspect local runs in Audio Studio")
    ui.add_argument("--runs", type=Path, default=Path("runs"))
    ui.add_argument("--port", type=int, default=0)
    ui.add_argument("--no-browser", action="store_true")
    live = commands.add_parser(
        "livekit", help="send one synthetic request to an authorized mock agent"
    )
    live.add_argument("--room", required=True)
    live.add_argument("--agent", required=True)
    live.add_argument(
        "--authorized-test",
        action="store_true",
        required=True,
        help="confirm isolated test room, mock operations and consent for local reply recording",
    )
    live.add_argument("--output", type=Path, default=Path("runs"))
    demo = commands.add_parser(
        "demo", help="compare both local receptionists and validate controls"
    )
    custom = commands.add_parser("run", help="test a JSON scenario against local receptionists")
    custom.add_argument("path", type=Path)
    custom.add_argument("--target", choices=["baseline", "hardened", "both"], default="hardened")
    inspect = commands.add_parser("inspect", help="verify and re-evaluate a saved journal offline")
    inspect.add_argument("recording", type=Path)
    reexecute = commands.add_parser(
        "replay", help="reconstruct audio and rerun the local simulator"
    )
    reexecute.add_argument("recording", type=Path)
    diff = commands.add_parser("compare", help="compare paired trials in two saved runs")
    diff.add_argument("baseline", type=Path)
    diff.add_argument(
        "candidate", type=Path, nargs="?", help="omit for both targets in a single run"
    )
    diff.add_argument("--baseline-target", choices=["baseline", "hardened"])
    diff.add_argument("--candidate-target", choices=["baseline", "hardened"])
    diff.add_argument("--max-median-increase-ms", type=float)
    for command in (demo, custom, reexecute, diff):
        command.add_argument("--output", type=Path, default=Path("runs"))
    for command in (demo, custom, reexecute):
        command.add_argument("--concurrency", type=int, default=4)
    schema = commands.add_parser("schema", help="print JSON Schema")
    schema.add_argument("kind", choices=["scenario", "event"])
    args = parser.parse_args(argv)
    try:
        if args.command == "dataset":
            from .benchmark import export_dataset, validate_dataset

            path = args.output if args.action == "export" else args.directory
            if args.action == "export":
                export_dataset(path)
            count = validate_dataset(path)
            print(
                f"VoxBench-1 | {count} synthetic test cases | verified files and SHA-256 | {path}"
            )
            return 0
        if args.command == "ui":
            from .studio import serve

            return serve(args.runs, args.port, not args.no_browser)
        if args.command == "livekit":
            from .adapters.livekit import LiveKitAdapter, TestRoom, test_case

            adapter = LiveKitAdapter(
                TestRoom.environment(args.room, args.agent, authorized=args.authorized_test)
            )
            completed = asyncio.run(
                run([test_case()], adapter=adapter, output=args.output, concurrency=1)
            )
            display(completed, False)
            return gate(completed.results)
        if args.command == "schema":
            model = Scenario if args.kind == "scenario" else Event
            print(json.dumps(model.model_json_schema(), indent=2))
            return 0
        if args.command == "compare":
            baseline = load(args.baseline)
            if args.candidate is None and len(baseline.plan.targets) != 2:
                raise ValueError("supply two recordings or a single run containing both targets")
            comparison = compare(
                baseline,
                load(args.candidate) if args.candidate else baseline,
                output=args.output,
                baseline_target=args.baseline_target,
                candidate_target=args.candidate_target,
                max_median_increase_ms=args.max_median_increase_ms,
            )
            print(
                f"SIMULATED   {comparison.regressions} regressions, {comparison.improvements} improvements"
            )
            print(f"Gate exit {comparison.status}. JSON and JUnit: {comparison.path}")
            return comparison.status
        if args.command in ("inspect", "replay"):
            archive = load(args.recording)
            controls = archive.plan.is_demo()
            if args.command == "inspect":
                print("OFFLINE   Verified file hashes. Re-evaluating recorded evidence.")
                display(archive.run, controls)
                status = exit_code(archive.run, controls)
                if archive.replay_mismatch:
                    print("Recorded replay mismatch.", file=sys.stderr)
                    return status or 1
                return status
            result = asyncio.run(replay(archive, output=args.output, concurrency=args.concurrency))
            display(result.run, controls)
            status = exit_code(result.run, controls)
            if result.differences:
                print("Replay mismatch: " + ", ".join(result.differences), file=sys.stderr)
                return status or 1
            print("Replay matched audio hashes and ordered session observations.")
            return status
        is_demo = args.command == "demo"
        cases = demo_cases() if is_demo else [read_scenario(args.path)]
        targets: tuple[Target, ...] = (
            ("baseline", "hardened") if is_demo or args.target == "both" else (args.target,)
        )
        completed = asyncio.run(
            run(
                cases,
                output=args.output,
                targets=targets,
                concurrency=args.concurrency,
                fixture_root=Path(".") if is_demo else args.path.parent,
            )
        )
        status = exit_code(completed, is_demo)
        display(completed, is_demo)
        if is_demo:
            print(
                "Demo controls matched." if status == 0 else "Unexpected demo result.", flush=True
            )
        return status
    except ValidationError as exc:
        for error in exc.errors(include_input=False)[:5]:
            field = _terminal(".".join(map(str, error["loc"])))
            print(f"Invalid {field}: {_terminal(error['msg'])}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"Invalid input: {_terminal(str(exc))}", file=sys.stderr)
        return 2
    except (OSError, ExceptionGroup) as exc:
        print(
            f"Execution failed ({type(exc).__name__}). Check files and output permissions.",
            file=sys.stderr,
        )
        return 3
    except KeyboardInterrupt:
        if args.command == "ui":
            print("Studio stopped.")
            return 0
        print("Interrupted. See the run manifest for partial results.", file=sys.stderr)
        return 130
