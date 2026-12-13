# Voxfuzz

[![Verify Voxfuzz](https://github.com/DialCraft/voxfuzz/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/DialCraft/voxfuzz/actions/workflows/ci.yml)

Voxfuzz is an open-source Python framework from [DialCraft](https://dialcrafthq.com)
for security, reliability and regression testing of voice AI agents.

An appointment is booked. The confirmation drops out. The caller asks again.
**Did the receptionist book twice?** Replay the same audio against two
scripted agents, then inspect the authorization decision and each write to
a fictional calendar alongside the audio the caller heard.

[Quickstart](#quickstart) · [Audio Studio](#audio-studio) · [VoxBench-1](#voxbench-1) · [Guide](docs/guide.md) · [Release checks](docs/release.md)

![Voxfuzz Audio Studio showing a silent first reply, a repeated request and different booking outcomes for baseline and hardened receptionists](docs/images/studio.jpg)

*Local simulated demo, delivered audio. The shaded interval is the first reply
with its samples muted. Both targets use the same audio conditions.*

## Quickstart

Use Python 3.11 or newer and [uv](https://docs.astral.sh/uv/getting-started/installation/).
The release checks use uv 0.13.4. Stop Studio with Ctrl+C.

```sh
git clone https://github.com/DialCraft/voxfuzz.git
cd voxfuzz
uv sync --locked
uv run --locked voxfuzz demo
uv run --locked voxfuzz ui
```

The demo uses synthetic English speech and a private mock calendar. Once
installed, it needs no network connection, API key, microphone or Node.js.
Studio opens a private loopback URL. Use `--no-browser` to print the link instead.

For a pip installation, activate a fresh virtual environment and run
`python -m pip install .` from the checkout. Then run `voxfuzz demo` and
`voxfuzz ui` directly. This release candidate is distributed outside PyPI.

## Audio Studio

1. Select **Missing confirmation** and play **Delivered**. Switch to **Original** to hear the first reply before processing.
2. Choose **Booking count**. The baseline commits two appointments. The hardened receptionist returns the original receipt on retry.
3. Choose evidence **#15** to inspect the second commit. Its audio offset is 8.45 seconds in the captured run. The observer clock separately measures simulator execution.
4. Select **Missing ledger**. A reply can be audible while both business checks remain inconclusive.

![Studio inspecting the second mock appointment, showing the event payload, observer time and corresponding audio offset](docs/images/evidence.jpg)

*Actual event from the same synthetic recording. A transcript alone cannot establish a write.*

## Run a regression

```sh
uv run --locked voxfuzz run src/voxfuzz/scenarios/missing-confirmation.json --target hardened
uv run --locked voxfuzz run src/voxfuzz/scenarios/expired-verification.json --target both
```

The first command should exit 0. The second intentionally exits 1 because
the baseline accepts an expired grant. Replace `RUN` below with the directory
printed by the second command. Inspection and replay preserve that failure.
The comparison checks for regressions from baseline to hardened.

```sh
uv run --locked voxfuzz inspect RUN
uv run --locked voxfuzz replay RUN
uv run --locked voxfuzz compare RUN
```

| Exit | Meaning |
| --- | --- |
| 0 | Checks passed or expected demo controls matched |
| 1 | A check failed, a regression occurred or replay diverged |
| 2 | Invalid input or incompatible recordings |
| 3 | Execution or storage error |
| 4 | Required evidence unavailable or skipped |
| 130 | Interrupted run |

Each finalized run includes `report.json`, `junit.xml`, scenario plans, WAVs,
an event journal, findings and a checksum index. The demo deliberately includes
a duplicate and unavailable evidence. Its raw JUnit contains failures even when
the demo exits 0. Gate CI on the hardened case. See the [CI example](examples/ci.yml).

## VoxBench-1

Export a local Hugging Face AudioFolder with 12 executable scenarios, five
synthetic sources and 12 reference responses. Choose a fresh destination.

```sh
uv run --locked voxfuzz dataset export --output voxbench-1
uv run --locked voxfuzz dataset validate voxbench-1
uv run --locked voxfuzz run voxbench-1/scenarios/partial-dropout.json --target hardened
```

The exporter accepts only reviewed package inputs. It never reads your runs.
Shared voices, audio and workflow connect every case, so **test** is the only
split. The [dataset card](src/voxfuzz/benchmark/card.md) explains labels, file
relationships, provenance, licensing and limits on interpretation.

## How the pieces fit

| Component | Responsibility |
| --- | --- |
| [Contracts](src/voxfuzz/contracts.py) and [engine](src/voxfuzz/engine.py) | Validate cases, derive trial seeds, process audio and enforce deadlines. |
| [Adapters](src/voxfuzz/adapters/) | Declare capabilities and emit typed observations. Missing prerequisites skip execution. |
| [Runtime guard](src/voxfuzz/guard/) | Enforce application-issued grants, validate arguments and reserve logical operations. |
| [Evaluators](src/voxfuzz/evaluation.py) | Link authorization, write counts and signal findings to journal event IDs. |
| [Archive](src/voxfuzz/archive.py) and [Studio](src/voxfuzz/studio/) | Verify files, re-evaluate observations offline and play back recorded clips. |
| [Benchmark](src/voxfuzz/benchmark/) | Build versioned fixtures from the same processor and seed recipe. |

Run `uv run --locked examples/guard.py` to see two calls share a mock receipt.
The [guide](docs/guide.md) covers custom WAVs, SQLite, deterministic replay,
comparison gates and the [LiveKit mock](examples/livekit_mock.py).

## Verification and limits

- **Simulated** runs use scripted turns with fictional state. The caller measures signal activity. It cannot assess intelligibility or conversational quality.
- **Offline** inspection reads saved artifacts. Replay runs the matching local simulator again. Audio offsets follow clip order and do not measure network latency.
- **LiveKit** is an optional, explicitly authorized media probe. Native SDK audio handling and an in-memory exchange were tested locally. A live room has not been verified. Audio cannot attest to remote authorization or writes.
- **Inconclusive** means evidence is missing. Such checks never count as passes.
- **Platform coverage** depends on the revision. Check the [hosted runs](https://github.com/DialCraft/voxfuzz/actions/workflows/ci.yml) for the six Windows, Linux and macOS jobs on Python 3.11 and 3.14.

Recordings remain on disk. Hashes cannot authenticate their author. Review
the [security policy and threat model](SECURITY.md) before handling artifacts.

[Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Apache-2.0](LICENSE)
