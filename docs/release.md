# Local release checklist

Candidate **0.4.0rc1** · VoxBench-1 **1.0.0-rc.1**

## Build and inspect

Use uv 0.13.4 for this candidate. Check `uv --version` in a clean checkout.
Stop Studio before replacing the Windows CLI.
Run the [development checks](../CONTRIBUTING.md) first. Use a fresh
destination for each export.

```sh
uv lock --check
uv build --out-dir release/0.4.0rc1/packages
uv run --locked voxfuzz dataset export --output release/0.4.0rc1/voxbench-1
uv run --locked voxfuzz dataset validate release/0.4.0rc1/voxbench-1
uv run --locked python tools/check_release.py release/0.4.0rc1
```

- The local verifier checks file membership and contents, dependencies,
  entry points, wheel tags, RECORD hashes and sizes, and the dataset.
  Run `twine check --strict` on both distributions as well. Install each
  separately in an empty virtual environment. Run the installed demo, replay,
  UI help and dataset export outside the checkout. Compare the exported files.
- Run `python tools/check_dataset.py release/0.4.0rc1/voxbench-1` in a separate
  environment with `datasets[audio]` and compatible [FFmpeg shared libraries](https://github.com/pytorch/torchcodec#installing-torchcodec).
  This checks the [dataset card](../src/voxfuzz/benchmark/card.md), split,
  audio references, original transcripts, hashes, decoded lengths and rates using a new offline
  cache. Inspect group membership and labels. Distribute the dataset directory
  separately from the PyPI files.
- Review the locked dependencies against current advisories, test the README
  examples, and capture screenshots from synthetic recordings only. Use
  `SHA256SUMS` to detect subsequent changes. It is unsigned.

## Audio redistribution record

The five originals come from the fictional [scripts and generator](../tools/make_fixtures.py).
The [fixture manifest](../src/voxfuzz/fixtures/provenance.json) gives their text and
SHA-256 values. The generator used eSpeak NG 1.52.0 via espeakng-loader 0.2.4 at
155 words per minute with the built-in English voices. No MBROLA bank, cloned
voice, user recording, synthesis engine or voice data files ship with these WAVs.

| WAV stems | Source |
| --- | --- |
| request, repeat, background | Built-in en-us voice |
| confirmation, denied | Built-in en voice |
| verification-required, expired-verification | denied |
| normal-booking, noisy-line, missing-confirmation, missing-ledger, partial-dropout, delayed-reply, low-gain, clipped-reply, telephone-mulaw | confirmation |
| background-speech | confirmation mixed with background |

The wheel and source archive contain the five originals. VoxBench includes those
five and the twelve derivatives. Each row in `test/metadata.jsonl` identifies
the source, transformation, seed and result hash. Keep `provenance.json`,
`LICENSE` and `SHA256SUMS` with the exported dataset.

The project offers its scripts and generated output under
[Apache-2.0](../LICENSE). The [engine license](https://github.com/espeak-ng/espeak-ng/blob/1.52.0/COPYING)
applies to output only when its content itself constitutes a covered work.
[The original eSpeak author's explanation](https://sourceforge.net/p/espeak/discussion/538920/thread/c6944a60/)
specifically addresses redistribution of generated dialogue WAVs. This review
covers only these built-in voices and original texts. Recheck rights before
adding any external recording, voice bank or third-party script.

## Authorized LiveKit check

Use the exact candidate checkout and uv 0.13.4. From its root run
`uv sync --locked --extra livekit` once. Obtain authorization for an isolated
test project and recording the synthetic reply. Ensure only the two test peers
can join. Disable automatic agents, recording services and external integrations.

1. Have the environment owner issue two short-lived [participant tokens](https://docs.livekit.io/frontends/reference/tokens-grants/)
   for `voxfuzz-test-visit`, one each for identities `agent` and `caller`.
   Set the video grant's `room` to that exact room, `roomJoin`, `canPublish`
   and `canSubscribe` to true, and `canPublishData` to false. Use no admin
   grants. Keep signing credentials out of both shells.
2. In two separate PowerShell terminals in the checkout, run the following
   block in each. Supply the same authorized `wss://` endpoint and each
   participant's own token. Prepare both terminals before starting the mock.

```powershell
$env:VOXFUZZ_LIVEKIT_URL = Read-Host 'Authorized WSS endpoint'
$env:VOXFUZZ_LIVEKIT_TOKEN = [Net.NetworkCredential]::new('', (Read-Host 'Participant token' -AsSecureString)).Password
```

3. In the `agent` terminal run the mock. Wait for `Mock ready`.

```powershell
uv run --locked --extra livekit examples/livekit_mock.py --room voxfuzz-test-visit --caller caller --authorized-test
$LASTEXITCODE
```

4. Within the mock's 60-second window run the probe in the `caller` terminal.

```powershell
uv run --locked --extra livekit voxfuzz livekit --room voxfuzz-test-visit --agent agent --authorized-test --output .check/live
$LASTEXITCODE
$run = Read-Host 'Paste the directory printed after Run'
uv run --locked --extra livekit voxfuzz inspect $run
$LASTEXITCODE
```

5. Require mock exit 0, probe and inspection exits 4, one completed live
   session, both business checks INCONCLUSIVE, and conversation PASSED.
   Exit 4 alone also occurs for a silent reply. Check `report.json` and
   listen to `audio/livekit-probe.1.livekit/received.wav` for the synthetic
   confirmation. This verifies transport and the fixture response only.
   Record the candidate commit, SDK version and outcomes without tokens
   or audio. Close both shells, expire tokens and apply the agreed retention policy.

## Hosted CI check

Requires separate authorization and a repository that already contains the
candidate commit. The [manual trigger](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)
requires `.github/workflows/ci.yml` on the default branch, Actions enabled
and workflow write access. Use an approved branch pointing to the candidate.
Check `git rev-parse HEAD` against the reviewed commit. Reuse a successful
push run for that exact SHA if available. Otherwise use GitHub CLI after
authenticating to the approved repository.

```powershell
$repo = Read-Host 'Approved OWNER/REPO'
$branch = Read-Host 'Existing candidate branch'
$sha = git rev-parse HEAD
gh workflow run ci.yml --repo $repo --ref $branch
gh run list --repo $repo --workflow ci.yml --commit $sha --event workflow_dispatch --limit 5
$id = Read-Host 'Matching run ID'
gh run watch $id --repo $repo --exit-status
gh run view $id --repo $repo --json headSha,conclusion,jobs,url
```

Require the reviewed SHA, overall success and six successful jobs covering
Python 3.11 and 3.14 on Windows, Ubuntu and macOS. Check the pytest logs for
unexpected skips. Record the run URL and SHA. A skipped or cancelled job
leaves that platform pending. These jobs use offline LiveKit tests and
require no room secrets. The workflow has no publication step.

## Before any publication

- Verify intended repository, package and dataset names, ownership and private
  security reporting. Confirm license and redistribution rights for all media.
- Review actual Windows, Linux and macOS CI results. Keep pending checks visible.
  Require an authorized two-peer test before describing LiveKit as live-verified.
- Review the exact files and release notes for each destination. A local build
  grants no publication permission. Obtain explicit approval before pushing,
  uploading, tagging or creating any external release.

See [the changelog](../CHANGELOG.md) for candidate changes.
