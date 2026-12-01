<p align="center">
	<a href="https://upbot.app/discord-bot-monitoring">
		<picture>
			<source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/upbothq/discord-bot-monitoring-python/main/.github/assets/upbot-logo-dark.svg">
			<img alt="Upbot" src="https://raw.githubusercontent.com/upbothq/discord-bot-monitoring-python/main/.github/assets/upbot-logo-light.svg" width="220">
		</picture>
	</a>
</p>

<h1 align="center">Discord Bot Monitoring for Python</h1>

<p align="center">
	<strong>Your Discord bot, seen from the inside.</strong><br>
	Uptime, shards, commands, traces, rate limits and memory for discord.py bots, in your <a href="https://upbot.app">Upbot</a> dashboard.
</p>

<p align="center">
	<a href="https://upbot.app/discord-bot-monitoring">Website</a>
	·
	<a href="https://dash.upbot.app">Dashboard</a>
	·
	<a href="https://github.com/upbothq/discord-bot-monitoring">discord.js version</a>
</p>

---

- **Shards**: status, gateway ping, guilds and members, with a status change reported within seconds.
- **Interactions**: p50/p95 response time, failed responses and commands left without an answer ("The application did not respond").
- **Errors per server**: Discord API errors with the missing permission, attributed to the command or event that made them.
- **Rate limits**: per route, global, and invalid requests before Cloudflare bans your bot.
- **Traces**: your SQL and HTTP calls inside every command and event, when OpenTelemetry is installed.
- **Memory**: discord.py cache sizes and the process memory.

Works with discord.py 2.0 and later, `Client`, `commands.Bot` and their auto-sharded versions, on Python 3.9 and later.

## Get started

1. In the [Upbot dashboard](https://dash.upbot.app), add a **Discord bot** monitor and copy its token.
2. Install the SDK:

```bash
pip install upbot-discord-bot-monitoring
```

3. Create the monitor next to your client, before `client.run()`:

```python
import os

import discord
from upbot_discord import BotMonitor

client = discord.Client(intents=discord.Intents.default())

BotMonitor(client, token=os.environ["UPBOT_TOKEN"])

client.run(os.environ["DISCORD_TOKEN"])
```

Your bot shows up in Upbot within seconds. `token` defaults to the `UPBOT_TOKEN` environment variable.

With a `commands.Bot`, you can also create it in `setup_hook`:

```python
class MyBot(commands.Bot):
    async def setup_hook(self) -> None:
        BotMonitor(self)
```

Before the login, the monitor follows the requests of discord.py through the client's `http_trace`. Created later, in `setup_hook` or `on_ready`, it adds itself to the HTTP session discord.py already opened.

## Options

| Option                | Default                 | Description                                                  |
| --------------------- | ----------------------- | ------------------------------------------------------------ |
| `token`               | `UPBOT_TOKEN`           | Monitor token from the Upbot dashboard.                      |
| `interactions`        | `True`                  | Measure interactions.                                        |
| `rate_limits`         | `True`                  | Count rate limits and invalid requests.                      |
| `tracing`             | `True`                  | Trace interactions when OpenTelemetry is set up.             |
| `events`              | `True`                  | Follow the Discord events the bot listens to.                |
| `interval`            | `10`                    | Report interval in seconds.                                  |
| `normalize_custom_id` | IDs replaced with `*`   | Groups dynamic custom IDs, e.g. `ticket:close:*`.            |
| `debug`               | `False`                 | Log what the SDK does.                                       |

When the client closes (`client.close()`, Ctrl+C, or SIGTERM when the bot has no handler of its own), the SDK reports its shards offline first, so a planned restart is not an outage.

## Traces

Install the OpenTelemetry extra, plus the instrumentations of the libraries you want in your traces:

```bash
pip install "upbot-discord-bot-monitoring[otel]" opentelemetry-instrumentation-aiohttp-client opentelemetry-instrumentation-asyncpg
```

Then import `upbot_discord.register` on the first line of your entry file, before your database and HTTP libraries:

```python
import upbot_discord.register  # noqa: F401

# isort: split
import discord
...
```

The `# isort: split` comment keeps isort and Ruff from sorting the import below discord.py.

`register` instruments every library that has an OpenTelemetry instrumentation installed, and is configured from the environment:

| Variable                   | Default       | Description                                   |
| -------------------------- | ------------- | --------------------------------------------- |
| `UPBOT_TOKEN`              |               | Monitor token from the Upbot dashboard.       |
| `UPBOT_TRACES_SAMPLE_RATE` | `1`           | Share of the traces to send, from `0` to `1`. |
| `OTEL_SERVICE_NAME`        | `discord-bot` | Name of the bot in the traces.                |

To pass options in code instead, call `start_tracing()` from `upbot_discord.otel` with `token`, `sample_rate`, `service_name` or `instrumentations`.

### Sampling

Each trace is kept or dropped as a whole, so a kept command keeps all its SQL and HTTP spans.

- Choose the share of traces in the bot's **Settings** in the dashboard. The SDK applies it on its next report, within seconds, without a restart.
- Below 100%, failed traces are always sent, so errors are never missed.
- The dashboard can only lower the rate set by `UPBOT_TRACES_SAMPLE_RATE` or `sample_rate`, never raise it.
- Once the plan's monthly trace quota is reached, only failed traces are sent.

## How it works

The SDK only reads public state of discord.py, with one exception:

- REST requests are followed through `http_trace`, the aiohttp trace configuration discord.py takes since 2.0. If you pass your own, the SDK adds its callbacks to it.
- Shards are read from the client (`shards`, `latency`, `is_ready()`), once a second.
- To attribute an API error to the command or event that made it, the SDK wraps the gateway parsers of the client's connection state (`client._connection.parsers`). It is the only private part of discord.py the SDK touches, and it has kept the same shape since discord.py 1.0. Without it, everything else keeps working.

A rate limit is a 429 Discord answered, or a bucket a response says is exhausted: discord.py then waits for its reset before the request returns, and that wait is counted.

Each Discord event the bot listens to (`on_message`, `on_member_join`…) gets a span that lasts until its listeners finish. discord.py starts every listener as a task while it parses the event, so the SDK swaps the task factory of the event loop for that parse only, a public asyncio API, to know which tasks belong to the event. Events without listeners get no span.

Forks of discord.py (py-cord, nextcord, disnake) are not supported.

---

<p align="center">
	<a href="https://upbot.app">upbot.app</a> · Uptime and performance monitoring for websites, APIs and Discord bots.
</p>
