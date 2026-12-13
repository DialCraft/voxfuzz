# Changelog

## 0.4.0rc1 (prerelease)

- Added reproducible VoxBench-1 export and validation. The dataset has 12 synthetic English cases in a single evaluation split with original and derived WAVs, executable scenarios, provenance, license and SHA-256 checksums.
- Added a Windows, Linux and macOS CI matrix, distribution checks, security policy, contribution guide and screenshots from an actual Studio demo.
- Check recorded signal measurements against simulated WAVs and withhold unreadable cached guard receipts without dispatching a second operation.
- Fixed receipt disclosure during revocation, cancellation at dispatch, and failure handling for audit callbacks. Isolated adapter state, deadlines and cancellation across queued jobs.
- Tightened ordered evidence checks, demo controls, recorded audio and seed validation, and PCM16 header checks. Retained replay mismatches in CLI gates and Studio.
- Added distribution metadata, console script and wheel RECORD verification. Extended offline dataset checks to caller and retry provenance.
- Updated CI and the example workflow to uv 0.13.4 to address three advisories in the previous CLI pin. Pinned the matching build backend and replaced a missing setup-uv revision with the verified v10.4.2 commit.
- Verify both the original and the normalized project metadata emitted by uv_build 0.13.4.
- Added a private security contact, issue templates and a link to hosted checks for each revision.
- The LiveKit checks use offline SDK exercises. Authorized live room verification remains pending.

## 0.3.0 (unreleased)

- Added a versioned voice adapter protocol, declared capabilities and an opt-in LiveKit media probe with a fictional mock receptionist.
- Added read-only loopback Audio Studio with run history, decoded waveforms, original and delivered playback, synchronized evidence, and comparisons within and across compatible runs.
- Distinguished offline review from simulated and live execution. Media-only tests leave business checks inconclusive.
- Verified 92 tests, browser interactions and a clean wheel install on Windows. The authorized live room check is pending.

## 0.2.0 (unreleased)

- Routed the hardened receptionist through a scoped authorization guard with in-memory or SQLite idempotency. Added an expired-grant regression case.
- Added offline inspection, deterministic local replay, paired regression checks, optional timing budgets and JUnit reports.

## 0.1.0 (unreleased)

- Added the local receptionist simulator, JSON contracts, bounded async runner and CLI.
- Added five synthetic WAV fixtures, seeded telephone and audio effects, and evidence-linked checks for authorization, booking counts and response audibility.
- Added portable run artifacts, a baseline comparison and explicit incomplete-evidence outcomes.
