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
	Uptime, shards, commands, traces, rate limits and memory for discord.py and disnake bots, in your <a href="https://upbot.app">Upbot</a> dashboard.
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
- **Memory**: cache sizes of the Discord library and the process memory.

Works with discord.py 2.0 and later and disnake 2.4 and later, their clients and bots, sharded or not, on Python 3.9 and later.

## Get started

1. In the [Upbot dashboard](https://dash.upbot.app), add a **Discord bot** monitor and copy its token.
2. Install the SDK:

```bash
pip install upbot-discord-bot-monitoring
```

3. Create the monitor next to your client, before `client.run()`:

```python
import os

import discord  # or disnake
from upbot_discord import BotMonitor

client = discord.Client(intents=discord.Intents.default())

BotMonitor(client, token=os.environ["UPBOT_TOKEN"])

client.run(os.environ["DISCORD_TOKEN"])
```

The SDK does not install a Discord library: it uses the one of your bot.

Your bot shows up in Upbot within seconds. `token` defaults to the `UPBOT_TOKEN` environment variable.

With a discord.py `commands.Bot`, you can also create it in `setup_hook`:

```python
class MyBot(commands.Bot):
    async def setup_hook(self) -> None:
        BotMonitor(self)
```

Before the login, the monitor follows the requests of discord.py through the client's `http_trace`. Created later, in `setup_hook` or `on_ready`, it adds itself to the HTTP session discord.py already opened. disnake takes no `http_trace`: the monitor joins its session when the bot connects to the gateway.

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

The SDK reads the public state of the library, and touches a few private parts where there is no public way, each with a fallback:

- REST requests are followed through aiohttp trace configurations. discord.py takes one since 2.0 (`http_trace`); if you pass your own, the SDK adds its callbacks to it. When the HTTP session is already open (created in `setup_hook`, or with disnake), the SDK adds its configuration to that session (private: `_HTTPClient__session`, aiohttp's `_trace_configs`). Without them, only the REST metrics are missing.
- Shards are read from the client (`shards`, `latency`, `is_ready()`), once a second.
- To attribute an API error to the command or event that made it, the SDK wraps the gateway parsers of the client's connection state (`client._connection.parsers`), the same in discord.py and disnake.
- A listener that raises fails its span: the SDK wraps `client._run_event`, through which both libraries run listeners. Commands, views and modals that raise are read from the logs of discord.py.

A rate limit is a 429 Discord answered, or a bucket a response says is exhausted: the library then waits for its reset before the request returns, and that wait is counted.

Each Discord event the bot listens to (`on_message`, `on_member_join`…) gets a span that lasts until its listeners finish. Both libraries start every listener as a task while they parse the event, so the SDK swaps the task factory of the event loop for that parse only, a public asyncio API, to know which tasks belong to the event. Events without listeners get no span.

### disnake

- The few requests between the login and the connection to the gateway are not seen: the SDK joins the session of disnake when the bot connects.
- disnake prints the errors of slash commands and views instead of logging them: those spans are not marked as failed. Their failed responses are still counted.

Other forks of discord.py (py-cord, nextcord) are not supported.

---

<p align="center">
	<a href="https://upbot.app">upbot.app</a> · Uptime and performance monitoring for websites, APIs and Discord bots.
</p>
