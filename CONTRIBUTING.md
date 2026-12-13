# Contributing to Voxfuzz

Use Python 3.11 or newer and uv. Run these commands at the checkout root.

```sh
uv sync --locked --extra livekit
uv run --locked --extra livekit ruff check
uv run --locked --extra livekit ruff format --check
uv run --locked --extra livekit pyright
uv run --locked --extra livekit pytest -q -W error
uv run --locked --extra livekit voxfuzz demo
```

The optional SDK tests use local frames and an in-memory transport. No room
credentials are needed. For a smaller development environment omit
`--extra livekit` consistently. Native SDK tests will skip.

## Submitting a change

1. Reproduce the issue with a fictional scenario. Include a regression test
   for the smallest affected contract, observation, adapter or UI path.
2. Keep simulated and live evidence separate. Missing observations must stay
   visible. Preserve compatibility for earlier recordings or document a migration.
3. Use synthetic or explicitly redistribution-approved fixtures. Supply origin,
   license, transcript and hashes. For VoxBench-1, review group membership,
   bump the dataset version when appropriate and regenerate in a new directory.
4. Run the checks above. Check Studio changes in a browser with demo data.
   For packaging changes, follow the [release checklist](docs/release.md).
5. Describe behavior, checks actually run and any unverified platforms.
   Update the changelog. Exclude generated runs, tokens, local databases,
   environments and release artifacts from your patch.

For sensitive defects, follow [SECURITY.md](SECURITY.md). Contributions should
be available under the project's [Apache-2.0 license](LICENSE).
