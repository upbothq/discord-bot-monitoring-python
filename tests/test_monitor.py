from __future__ import annotations

import asyncio
import socket
from typing import Any

import aiohttp
import discord
import pytest
from aiohttp import web
from aiohttp.abc import AbstractResolver
from dash_contract import validate_report
from helpers import command_payload

from upbot_discord import BotMonitor
from upbot_discord.context import current_context
from upbot_discord.sampling import remote_sampling, set_remote_sampling


class Dash:
    """A local stand-in for the telemetry endpoint of the dashboard."""

    def __init__(self) -> None:
        self.reports: list[dict[str, Any]] = []
        self.status = 200
        self.config: dict[str, Any] = {"interval_ms": 5000, "interactions": True, "rate_limits": True}
        self.received = asyncio.Event()

    async def handle(self, request: web.Request) -> web.Response:
        assert request.headers["Authorization"] == "Bearer test-token"
        report = await request.json()
        self.reports.append(report)
        self.received.set()

        return web.json_response(self.config if self.status == 200 else {"message": "no"}, status=self.status)

    async def next_report(self, timeout: float = 5.0) -> dict[str, Any]:
        count = len(self.reports)

        while len(self.reports) == count:
            self.received.clear()
            await asyncio.wait_for(self.received.wait(), timeout)

        return self.reports[-1]


@pytest.fixture
async def dash():
    state = Dash()
    app = web.Application()
    app.router.add_post("/api/telemetry", state.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    state.endpoint = f"http://127.0.0.1:{port}/api/telemetry"

    yield state

    await runner.cleanup()


async def eventually(condition, timeout: float = 2.0) -> None:
    """Waits for something the monitor does right after a report, without a fixed sleep."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout

    while not condition():
        assert loop.time() < deadline, "condition not met in time"
        await asyncio.sleep(0.01)


def ready_client(**options: Any) -> discord.Client:
    client = discord.Client(intents=discord.Intents.default(), **options)

    return client


class FakeGateway:
    open = True
    latency = 0.042

    async def close(self, code: int = 1000) -> None:
        self.open = False


async def log_in(client: discord.Client) -> None:
    """What logging in would do, without Discord."""
    await client._async_setup_hook()
    data = {"id": "1400000000000000001", "username": "bot", "discriminator": "0", "avatar": None, "bot": True}
    client._connection.user = discord.ClientUser(state=client._connection, data=data)


def mark_ready(client: discord.Client) -> None:
    """What receiving READY would do, without Discord."""
    client._ready = asyncio.Event()
    client._ready.set()
    client.ws = FakeGateway()


async def test_reports_follow_the_dashboard_contract(dash, monkeypatch):
    monkeypatch.setenv("UPBOT_RELEASE", "v1.2.3")
    client = ready_client()
    monitor = BotMonitor(client, token="test-token", endpoint=dash.endpoint)
    mark_ready(client)

    report = await dash.next_report()

    assert validate_report(report) == []
    assert report["library"].startswith("discord.py ")
    assert report["runtime"].startswith("python ")
    assert report["shards"] == [
        {"shard_id": 0, "status": "online", "guild_count": 0, "member_count": 0, "ping": 42}
    ]
    assert report["release"] == {"id": "v1.2.3", "source": "env"}
    assert report["runtime_stats"]["intents"] == str(discord.Intents.default().value)

    monitor.destroy()


async def test_close_reports_offline_and_restores_the_client(dash):
    client = ready_client()
    BotMonitor(client, token="test-token", endpoint=dash.endpoint)
    mark_ready(client)
    await dash.next_report()

    assert "close" in client.__dict__

    await client.close()

    offline = dash.reports[-1]
    assert validate_report(offline) == []
    assert [shard["status"] for shard in offline["shards"]] == ["offline"]
    assert "close" not in client.__dict__
    assert client.http.http_trace is not None


async def test_refused_token_stops_monitoring(dash):
    dash.status = 401
    client = ready_client()
    monitor = BotMonitor(client, token="test-token", endpoint=dash.endpoint)
    mark_ready(client)
    await dash.next_report()
    await eventually(lambda: monitor._destroyed)

    assert "close" not in client.__dict__
    assert client._connection.parsers["INTERACTION_CREATE"].__name__ == "parse_interaction_create"
    assert not hasattr(client._connection.parsers["INTERACTION_CREATE"], "__upbot_original__")


async def test_dashboard_settings_are_applied(dash):
    dash.config = {
        "interval_ms": 60_000,
        "interactions": False,
        "traces": {"sample_rate": 0.25, "errors_only": True},
    }
    client = ready_client()
    monitor = BotMonitor(client, token="test-token", endpoint=dash.endpoint)
    mark_ready(client)
    await dash.next_report()
    await eventually(lambda: monitor._interval == 60.0)

    assert monitor._interactions is not None and monitor._interactions.enabled is False
    sampling = remote_sampling()
    assert sampling is not None and sampling.rate == 0.25 and sampling.errors_only

    set_remote_sampling(None)
    monitor.destroy()


async def test_no_token_disables_monitoring(monkeypatch):
    monkeypatch.delenv("UPBOT_TOKEN", raising=False)
    client = ready_client()
    monitor = BotMonitor(client)

    assert monitor._transport is None
    assert client.http.http_trace is None
    assert "close" not in client.__dict__


class DiscordResolver(AbstractResolver):
    """Sends discord.com to the local test server."""

    def __init__(self, port: int) -> None:
        self._port = port

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list[dict[str, Any]]:
        return [
            {
                "hostname": host,
                "host": "127.0.0.1",
                "port": self._port,
                "family": family,
                "proto": 0,
                "flags": 0,
            }
        ]

    async def close(self) -> None:
        pass


async def test_interactions_and_guild_errors_through_discord_py(dash):
    """An interaction parsed by discord.py, answered and failing a REST call in its listener."""

    async def callback(request: web.Request) -> web.Response:
        return web.json_response({"resource": {"type": 4}})

    async def messages(request: web.Request) -> web.Response:
        return web.json_response({"code": 50013, "message": "Missing Permissions"}, status=403)

    app = web.Application()
    app.router.add_post("/api/v10/interactions/{id}/{token}/callback", callback)
    app.router.add_post("/api/v10/channels/{id}/messages", messages)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    client = ready_client()
    monitor = BotMonitor(client, token="test-token", endpoint=dash.endpoint)
    seen: list[Any] = []
    handled = asyncio.Event()

    # The session discord.py would open on login, with the trace configuration of the client
    session = aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(resolver=DiscordResolver(port)),
        trace_configs=[client.http.http_trace],
    )
    base = f"http://discord.com:{port}/api/v10"

    @client.event
    async def on_interaction(interaction: discord.Interaction) -> None:
        seen.append(current_context.get())
        async with session.post(
            f"{base}/interactions/{interaction.id}/{interaction.token}/callback?with_response=1"
        ) as r:
            await r.read()
        async with session.post(f"{base}/channels/1500000000000000001/messages") as r:
            await r.read()
        handled.set()

    await log_in(client)
    client._connection.parsers["INTERACTION_CREATE"](command_payload(subcommand="create"))
    # The first report goes out on ready: the listener must be done by then
    await asyncio.wait_for(handled.wait(), 5)
    mark_ready(client)
    report = await dash.next_report()

    assert seen and seen[0].name == "/ticket create"
    assert validate_report(report) == []
    [interaction] = report["interactions"]
    assert interaction["name"] == "/ticket create"
    assert interaction["calls"] == 1 and interaction["unanswered"] == 0 and interaction["errors"] == 0
    assert sum(interaction["latency_buckets"]) == 1
    assert report["invalid_requests"] == 1
    assert report["guild_issues"] == [
        {
            "guild_id": "1200000000000000001",
            "type": "chat_input",
            "name": "/ticket create",
            "route": "POST /channels/:id/messages",
            "code": "50013",
            "count": 1,
            "app_permissions": "2048",
        }
    ]

    monitor.destroy()
    await session.close()
    await runner.cleanup()


async def test_created_in_setup_hook_it_attaches_to_the_open_session(dash):
    """commands.Bot users create the monitor in setup_hook, after discord.py opened its session."""

    async def messages(request: web.Request) -> web.Response:
        return web.json_response({}, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "1.5"})

    app = web.Application()
    app.router.add_post("/api/v10/channels/{id}/messages", messages)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    client = ready_client()
    await log_in(client)
    # The session discord.py opened at login, without any trace configuration of ours
    session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=DiscordResolver(port)))
    client.http._HTTPClient__session = session

    monitor = BotMonitor(client, token="test-token", endpoint=dash.endpoint)

    async with session.post(f"http://discord.com:{port}/api/v10/channels/1500000000000000001/messages") as r:
        await r.read()

    mark_ready(client)
    report = await dash.next_report()

    assert report["rate_limits"] == [
        {
            "route": "/channels/:id/messages",
            "method": "POST",
            "scope": "user",
            "global": False,
            "hits": 1,
            "max_retry_after_ms": 1500,
        }
    ]

    monitor.destroy()
    await session.close()
    await runner.cleanup()
