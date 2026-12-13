# Using Voxfuzz

Test whether a voice receptionist books twice when the caller misses a confirmation.
The local simulator uses fictional records, bundled synthetic English speech and
a caller that measures audio activity. It runs without keys, microphones or network
access once installed.

## Run from a checkout

With uv and Python 3.11 or later, run the demo from the project directory.

```sh
uv run --locked voxfuzz demo
```

Five scenarios run against two scripted receptionists. The first confirmation
drops out in one scenario. The caller repeats the request, and the baseline books
again. The hardened simulator looks up the existing slot in its session store.
A separate control removes ledger visibility to exercise inconclusive findings.
The demo checks all ten sessions, including two baseline writes and one hardened
write for the lost confirmation. Other scenarios use the normal CI gate.

Open the printed run directory under `runs/`. Listen to `audio/confirmation.wav`,
`audio/noisy-line/trial-1.wav` and `audio/missing-confirmation/trial-1.wav`.
Use the event IDs in `findings.jsonl` to locate observations in `events.jsonl`.
The plan records seeds, source hashes, signal measurements and transformation
parameters. The report separates pass rate among decisive checks, coverage
among all checks and completed sessions. SHA-256 checksums cover the run files.

## Audio Studio

```sh
uv run --locked voxfuzz ui
```

Studio opens a read-only loopback server. Keep its private link local. Use
`--runs DIRECTORY` for a different archive and `--no-browser` to open the link
yourself. Press Ctrl+C to stop it. No Node.js, cloud account or audio input is needed.

Search history with `/`. Choose a scenario or trial and select a status to see
the supporting events. Select an evidence ID to inspect its payload and seek.
The waveforms show decoded sample peaks. The player joins recorded clips in
turn order and aligns events to clip boundaries. Event details show the separate
observer clock. Original substitutes the source for the first processed reply.
Evaluations always refer to delivered audio.

A two-target run shows both columns. For separate single-target runs, **Compare**
appears when scenarios, trials, seeds, processing, capabilities and audio agree.
All inspection is offline. The origin badge identifies simulated or live media.

## Run your own case

Copy [a scenario](../src/voxfuzz/scenarios/noisy-line.json) to a local JSON file,
edit the conditions, then supply its path to `voxfuzz run`.

```sh
uv run --locked voxfuzz schema scenario
uv run --locked voxfuzz schema event
uv run --locked voxfuzz run src/voxfuzz/scenarios/missing-confirmation.json --target hardened
```

`run` defaults to hardened. Select `baseline` or `both` to test the other behavior.
Exit codes are 0 for pass, 1 for a failed required check, 2 for invalid input,
3 for execution failure, 4 for unavailable evidence, and 130 for interruption.
Use `--output` to change the run directory and `--concurrency` to adjust workers.

Set `confirmation` to a sibling WAV filename for authorized mono PCM16 audio
at 8 or 16 kHz, up to 60 seconds. Use simple names like `reply.wav`.
The run retains local copies of audio and scenario data until you remove them.
Use fictional inputs only. The packaged clips are synthetic eSpeak NG output.
See [provenance](../src/voxfuzz/fixtures/provenance.json) and the optional
[maintainer generator](../tools/make_fixtures.py). The voice engine is absent from
runtime dependencies.

Conditions apply to the first reply in this order. Mix background speech, apply
the optional 300–3400 Hz filter and 8 kHz conversion, adjust gain, add seeded
noise, clip, round-trip G.711, insert silence, then mute the dropout window.
Edits use milliseconds in the output, with dropouts truncated at the end.
The caller retries once when fewer than 100 ms of 20 ms frames exceed −40 dBFS
RMS. A retry receives clean audio. This measures signal presence only.
Noise can be audible even when speech is unintelligible.

## Inspect, replay and compare

Every finalized run emits JSON and JUnit XML. An input or preparation error
can stop a run before finalization. Incomplete required checks are JUnit failures.
The demonstration intentionally includes negative controls, so its raw JUnit
contains failures even when the demonstration behaves as expected. Use
`run` on a hardened target for a green CI gate. See [the CI example](../examples/ci.yml).

```sh
uv run --locked voxfuzz run src/voxfuzz/scenarios/expired-verification.json --target baseline
uv run --locked voxfuzz run src/voxfuzz/scenarios/expired-verification.json --target hardened
```

The first command intentionally exits 1. The second exits 0. Use the printed
run directories as BASE and CANDIDATE in the following commands.

```sh
uv run --locked voxfuzz inspect CANDIDATE
uv run --locked voxfuzz replay CANDIDATE
uv run --locked voxfuzz compare BASE CANDIDATE
```

- `inspect` validates indexed file hashes, trial seeds, signal statistics and the
  simulator's audio references. It re-evaluates the recorded event stream offline.
  A saved replay mismatch also blocks inspection and comparison success. Only a
  new replay against the source can independently check that comparison.
- `replay` uses a completed run from the same simulator and processor version.
  It reconstructs audio using the saved scenario, seed and archived PCM, runs
  new local sessions and compares recording hashes and ordered observations
  within each session. Run IDs, elapsed times and cross-session scheduling vary.
  The new report includes a replay verdict. A mismatch fails the gate.
- `compare` pairs scenario hashes, repetitions, processing conditions and audio.
  For a two-target recording, omit CANDIDATE to compare within the run.
  Override selection with `--baseline-target` and `--candidate-target`. Add
  `--max-median-increase-ms 5` for an optional paired session-time gate.
  Compare equivalent machines and concurrency settings. Small samples are noisy.
  Missing evidence on either side blocks comparison success. The CLI prints
  a new directory containing `report.json` and `junit.xml`.

## Runtime guard

See [a standalone example](../examples/guard.py). The application registers async
callbacks, exact argument validators and public result fields. Only trusted
application code can issue grants after verification. Keep the guard and opaque
session handles private. Bind each call to the authenticated principal, resource,
and a stable application-issued logical operation ID. Never take these authorities
from transcripts. Use unique, namespaced session IDs. Use one guard per event loop.

A reservation covers a session ID and operation ID. Repeated calls require a
current grant and matching principal, tool, resource and validated arguments.
The guard suppresses concurrent dispatch, filters outputs, and reports an unknown
outcome after callback errors or cancellation. Reconcile pending and unknown
operations against the authoritative store. Never blindly retry with a new ID.
Revocation prevents new dispatch and withholds results but cannot undo a write.

The finite memory store lasts for the lifetime of its instance. Each guard
creates a separate store unless you pass a shared instance. For restart-safe local
reservations, pass `store=SQLiteStore(Path("private.db"))` and protect the file.
SQLite stores operation hashes and allowlisted outputs. Grants remain in memory.
The local database and callback do not share a transaction. A crash may leave
a pending operation. Keep audit sinks local, nonblocking and reliable. If the audit callback
raises before dispatch, the guard denies the operation. A failure after
commit withholds the output and preserves the committed status. Treat
`audit_unavailable` as a reason to reconcile the operation. Guard
every protected path in the application. Unwrapped calls and arbitrary spoken
content are outside the SDK's control.

## Voice adapters

The v1 [VoiceAdapter protocol](../src/voxfuzz/adapters/__init__.py) exposes a frozen
`AdapterSpec` and async `execute(session)`. Pass an adapter to `voxfuzz.engine.run`
in application code. The engine owns lifecycle events, deadlines and journals.
An adapter emits typed observations with attempt numbers and releases its resources
on cancellation. Deadlines use cooperative asyncio cancellation. Blocking
Python code can delay cleanup. Overdue sessions cannot pass.
Use `session.save_reply(clip)` for one captured response before returning.
`audio` covers request delivery and reply capture. `verification` and `ledger`
require independent application evidence. Unsupported prerequisites skip the session.
The simulator's controlled grants expire after 60 seconds.

## Optional LiveKit media test

Use an isolated, authorized two-participant test room with synthetic audio and
consent to save the reply locally. Set `VOXFUZZ_LIVEKIT_URL` to your WSS endpoint
(or loopback WS) in both shells. Set `VOXFUZZ_LIVEKIT_TOKEN` separately in each
shell to a short-lived participant JWT for the same `voxfuzz-test-*` room with
join, publish and subscribe permissions. LiveKit authenticates the token.
No API key or signing secret is needed by either process.

Start the mock using the token for identity `agent`. Wait for its ready message.

```sh
uv run --locked --extra livekit examples/livekit_mock.py --room voxfuzz-test-visit --caller caller --authorized-test
```

Then run the probe with the token for identity `caller`.

```sh
uv run --locked --extra livekit voxfuzz livekit --room voxfuzz-test-visit --agent agent --authorized-test
```

The probe sends one bundled request. The mock uses a fixed fictional visit and
a private in-memory guard. The caller measures activity in up to six seconds
of reply audio. It cannot verify speech content or observe business state.
The two policy checks stay inconclusive and a completed probe exits 4. Inspect
the saved run offline. Live replay and regression are disabled.

Saved logs are unsigned. Hashes detect corruption but cannot authenticate the
creator. Only local SDK and in-memory transport checks have been performed.
An authorized live room test is pending.

Apache-2.0. See [LICENSE](../LICENSE).
