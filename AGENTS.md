# AGENTS.md — discord-bot-monitoring-python

Python SDK of Upbot for discord.py and disnake bots, published on PyPI as `upbot-discord-bot-monitoring`, imported as `upbot_discord`. The discord.js SDK lives in `upbothq/discord-bot-monitoring`.

## The contract comes from the dashboard

- The report format is the one `POST /api/telemetry` of the dashboard validates (`StoreTelemetryRequest` in the dash repository, `docs/api-telemetry.md` in the discord.js SDK). `tests/dash_contract.py` checks every test report against those rules: update it when the dashboard changes them.
- A new feature starts in the dashboard, then the discord.js SDK, then here. Port it from the contract and the discord.js behaviour, not by translating the TypeScript line by line.
- Keep option names and environment variables aligned with the discord.js SDK (`UPBOT_TOKEN`, `UPBOT_TRACES_SAMPLE_RATE`, `UPBOT_RELEASE`, `OTEL_SERVICE_NAME`), in snake_case.

## discord.py and disnake

- Public APIs only, except `client._connection.parsers` (see "How it works" in the README). Do not add other private accesses without a fallback when they are missing.
- Supported: discord.py 2.0.0 and later, disnake 2.4.0 and later, Python 3.9 and later. No other forks.
- The library is read from the client (`library.py`), never imported: the SDK installs neither.
- Nothing the SDK does may raise into the bot: every hook catches its own errors.

## Commands

```sh
uv run pytest                     # tests, latest discord.py
uv run --isolated --python 3.11 --with "discord.py==2.0.0" --with "disnake==2.4.0" pytest
uv run ruff check src tests
uv run ruff format src tests
```

Release: bump `version` in `pyproject.toml`, commit, tag `vX.Y.Z` and push the tag. The release workflow publishes to PyPI with trusted publishing.
