# Voxfuzz

Test whether a voice receptionist books twice after a lost confirmation.
Voxfuzz runs two scripted receptionists against the same synthetic audio.
The default demo uses fictional records and needs no API key or microphone.

```console
voxfuzz demo
voxfuzz ui
```

Inspect actual WAV peaks and playback, policy decisions, committed writes
and the events behind each evaluation. Studio serves a private, read-only
loopback page. Stop it with Ctrl+C. No Node.js runtime is required.

```console
voxfuzz dataset export --output voxbench-1
voxfuzz dataset validate voxbench-1
```

VoxBench-1 contains synthetic English test fixtures. The demo includes
deliberate negative controls. Audio activity cannot prove intelligibility
or a successful booking. The optional LiveKit extra requires an authorized
synthetic test room. End-to-end live verification is pending.

Requires Python 3.11+. Licensed under Apache-2.0.
