---
pretty_name: VoxBench-1
license: apache-2.0
language:
- en
size_categories:
- n<1K
tags:
- audio
- synthetic
- voice-agents
- evaluation
- reliability
configs:
- config_name: default
  data_files:
  - split: test
    path: "test/**"
---

# VoxBench-1

**Version 1.0.0-rc.1** · 12 scripted cases · English · evaluation only

Would a receptionist write a second appointment after the first confirmation goes silent?
These fixtures pair one fictional visit request with a reference reply, controlled
changes to the audio and explicit expectations for the mock booking operation.
The rows contain test inputs and reference labels. No measured system scores are included.

## Use locally

From a Voxfuzz 0.4.0rc1 checkout, run the following with a new output directory.

```sh
uv run --locked voxfuzz dataset export --output voxbench-1
uv run --locked voxfuzz dataset validate voxbench-1
uv run --locked voxfuzz run voxbench-1/scenarios/missing-confirmation.json --target both
```

The last command intentionally exits 1 when the baseline duplicates the visit.
The hardened target should reuse the first write. Validation compares the entire
export to the packaged reference, including the card and split. Run it before
adding repository files or local edits.

To read the folder with Hugging Face Datasets, install `datasets[audio]` separately.
The audio loader needs its codec dependencies even when later decoding is disabled.

```python
from datasets import Audio, load_dataset

cases = load_dataset("./voxbench-1", split="test")
for name in ("audio", "source", "caller", "retry"):
    cases = cases.cast_column(name, Audio(decode=False))
print(cases.column_names)
```

## Reading a case

In the exported dataset, each row of `test/metadata.jsonl` has an ID, revision,
scenario path, decimal trial seed, settings, SHA-256 hashes, expected action,
expected write count and evidence availability. All `*_file_name` fields
are relative to `test/`. Other paths start at the dataset root.

| File field | Meaning |
| --- | --- |
| `caller_file_name` | Synthetic initial request |
| `retry_file_name` | Scripted retry, used only if needed |
| `source_file_name` | Clean reference response before processing |
| `audio_file_name` | First reference response after processing |
| `background_path` | Optional synthetic competing speech |

The transcript describes **source** words. A muted response has no audible
words. When a grant is expired, the reference is a refusal even if a faulty
system confirms a booking. The application must supply trusted authorization
and ledger evidence. Keep labels, reference replies and transcripts out of the
agent's input. Only the appropriate caller audio belongs in a user turn.

## Construction and evaluation

All originals were generated with eSpeak NG 1.52.0 from fictional scripts.
`provenance.json` lists voices, hashes and the seed recipe.
Mono PCM16 WAVs use 16 kHz or 8 kHz for telephone conditions. Voxfuzz processor
v1 applies configured overlap, filtering, gain, PCG64 noise, clipping, codec,
silence insertion and dropout in that order. The six core cases exercise normal
booking, telephone noise, a lost reply, a missing ledger, absent verification and
an expired grant. Six additional cases isolate individual audio conditions.

Run each scenario with identical seeds on both targets. Compare observed writes
against the intended action and inspect authorization decisions. Report failures,
inconclusive findings and execution errors separately. The ledger-disabled case
must remain inconclusive on business checks. The caller retries a permitted
request once if fewer than 100 ms of 20 ms frames exceed −40 dBFS RMS.
This is an activity check. Noise can pass without intelligible speech.

## Split policy and limitations

Every row shares scripts, voices, source clips or the visit workflow. The entire
connected group `fictional-visit-en-01` belongs to **test**. There is no training
or validation partition. Never randomly split these rows, use derivatives for
training or treat the variants as independent speakers. Exclude all source and
derived audio hashes, scripts and voice identities from development data. These
public controls cannot measure unseen-task generalization or rule out prior
exposure. Use independent recordings and scenario families for new splits.

This small synthetic set is for regression debugging. It cannot establish
language coverage, recognition quality, safety, live network behavior or
production reliability. No real call recordings, customer data, access tokens
or local run archives are collected by the exporter.

## License and integrity

The project supplies the synthetic audio, scripts, scenarios and metadata under
[Apache-2.0](LICENSE). The synthesis engine is not distributed here. See
`manifest.json` for version and split counts and
`SHA256SUMS` for all other files. Checksums detect byte changes
but do not establish authorship. Release a new version for changes to inputs,
processing, expectations or split membership.
