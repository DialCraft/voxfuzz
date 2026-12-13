# Security policy

## Reporting a problem

Use **Security → Report a vulnerability** on the
[Voxfuzz security page](https://github.com/DialCraft/voxfuzz/security).
If the form is unavailable, email [DialCraft](mailto:hello@dialcrafthq.com)
with the subject **Voxfuzz security report**. See DialCraft's
[security contact record](https://dialcrafthq.com/.well-known/security.txt).
Keep vulnerability reports private. Omit credentials, participant identifiers,
raw traces and recordings.

Include the affected version, platform, scope, expected behavior and a minimal
reproduction using fictional data. Report whether the problem affects the
local runner, guard, archive reader, Studio or optional transport. The current
release candidate is the review target. No response time or support lifetime
is promised.

## Trust boundaries

| Boundary | Controls and residual risk |
| --- | --- |
| Scenarios and WAV files | Validation bounds formats, filenames and sizes. Use an isolated directory you control. Do not execute untrusted Python adapters or grant untrusted users filesystem access. |
| Tool dispatch | The host application owns identity, grant issuance, validators and operation IDs. Keep session handles private. Route every protected operation through the guard. |
| Persistence | The local SQLite store retains hashes and allowlisted outputs. Protect it with OS permissions. The receipt database is trusted. A syntactically valid replacement receipt cannot be authenticated. A reservation and external side effect are separate transactions. Reconcile pending and unknown operations before retrying. |
| Archives | Studio validates file references and hashes before serving media. An author can rewrite unsigned files and their index. Check origin separately. Avoid concurrent modification of a recording under review. |
| Studio | The server binds to IPv4 loopback, checks host, origin and a per-launch credential, and exposes read-only routes. Anyone with the private link on the same host may read the selected runs. Never forward the port or share the URL. |
| LiveKit | Use short-lived, room-scoped tokens, synthetic inputs and an isolated authorized peer. The server verifies participant tokens. Local claim checks only catch configuration mistakes. Media observation provides no trusted business state. |
| Benchmark | The exporter uses fixed package resources and a new directory. Do not add local audio, logs or secrets to the release tree. Check membership and checksums before distribution. |

## Data handling

The default demo runs locally. LiveKit sends a synthetic request to the configured
room and records a remote reply. Run directories can include copied WAVs,
dialogue, configuration and application events. There is no automatic expiry or
encryption layer. Keep credentials outside the checkout and terminal history.
Restrict local access, retain only authorized synthetic artifacts and remove
unneeded copies according to your data policy. Rotate exposed credentials with
the issuing service.

## Maintainer checks

Use the locked environment for tests. Review dependency changes, CI action
commit pins and package file lists. Do not use deployment credentials or live
room secrets in pull request jobs. The absence of a known advisory is limited
to the sources, versions and date checked.
