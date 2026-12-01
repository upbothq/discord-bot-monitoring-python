"""The same monitor on a disnake bot: no http_trace, no callback type sent back, errors printed."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from dash_contract import validate_report
from helpers import command_payload
from test_monitor import Dash, DiscordResolver, eventually
from test_otel import global_memory

from upbot_discord import BotMonitor
from upbot_discord.library import detect_library

disnake = pytest.importorskip("disnake")


@pytest.fixture
async def dash():
    state = Dash()
    app = web.Application()
    app.router.add_post("/api/telemetry", state.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    state.endpoint = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/api/telemetry"

    yield state

    await runner.cleanup()


class FakeGateway:
    open = True
    latency = 0.03

    async def close(self, code: int = 1000) -> None:
        self.open = False


async def fake_discord(routes: dict[str, Any]) -> tuple[web.AppRunner, int]:
    app = web.Application()

    for path, handler in routes.items():
        app.router.add_route("*", path, handler)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()

    return runner, site._server.sockets[0].getsockname()[1]


def log_in(client: Any, port: int) -> aiohttp.ClientSession:
    """What disnake's login does: the user, and the HTTP session it opens without any trace."""
    data = {"id": "1400000000000000001", "username": "bot", "discriminator": "0", "avatar": None, "bot": True}
    client._connection.user = disnake.ClientUser(state=client._connection, data=data)
    session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=DiscordResolver(port)))
    client.http._HTTPClient__session = session

    return session


def test_the_library_is_read_from_the_client():
    library = detect_library(disnake.Client(intents=disnake.Intents.default()))

    assert library.name == "disnake"
    assert library.label == f"disnake {disnake.__version__}"
    assert library.supported


async def test_a_disnake_bot_reports_interactions_through_its_session(dash):
    callbacks: list[Any] = []

    async def callback(request: web.Request) -> web.Response:
        callbacks.append(await request.json())
        # disnake does not ask for the response: Discord answers with an empty body
        return web.Response(status=204)

    async def follow_up(request: web.Request) -> web.Response:
        return web.json_response({"id": "1800000000000000001"})

    runner, port = await fake_discord(
        {
            "/api/v10/interactions/{id}/{token}/callback": callback,
            "/api/v10/webhooks/{id}/{token}/messages/@original": follow_up,
        }
    )
    client = disnake.Client(intents=disnake.Intents.default())
    # Created before the login, like most bots do: there is no session to join yet
    monitor = BotMonitor(client, token="test-token", endpoint=dash.endpoint)

    assert not monitor._http.attached

    session = log_in(client, port)
    base = f"http://discord.com:{port}/api/v10"
    done = asyncio.Event()

    @client.event
    async def on_interaction(interaction: Any) -> None:
        async with session.post(
            f"{base}/interactions/{interaction.id}/{interaction.token}/callback", json={"type": 5}
        ) as r:
            await r.read()
        done.set()

    # READY: the session is open, the monitor joins it
    monitor._on_gateway_ready()
    assert monitor._http.attached

    payload = command_payload(subcommand="create")
    # disnake also reads the channel of the interaction
    payload["channel"] = {
        "id": "1500000000000000001",
        "type": 0,
        "guild_id": payload["guild_id"],
        "name": "general",
    }
    client._connection.parsers["INTERACTION_CREATE"](payload)
    await asyncio.wait_for(done.wait(), 5)

    tracked = monitor._interactions._by_id["1100000000000000001"]
    # The deferred response is read from the request body
    assert tracked.awaiting_follow_up

    async with session.patch(
        f"{base}/webhooks/1400000000000000001/{tracked.token}/messages/@original", json={}
    ) as r:
        await r.read()

    assert not tracked.awaiting_follow_up

    client._ready = asyncio.Event()
    client._ready.set()
    client.ws = FakeGateway()
    report = await dash.next_report()

    assert validate_report(report) == []
    assert report["library"] == f"disnake {disnake.__version__}"
    [interaction] = report["interactions"]
    assert interaction["name"] == "/ticket create"
    assert interaction["calls"] == 1 and interaction["unanswered"] == 0
    assert sum(interaction["latency_buckets"]) == 1
    assert report["shards"][0]["status"] == "online"

    monitor.destroy()
    await session.close()
    await runner.cleanup()


async def test_a_disnake_listener_that_raises_fails_its_event_span(dash, capsys):
    from opentelemetry.trace import StatusCode

    memory = global_memory()
    client = disnake.Client(intents=disnake.Intents.default())
    loop = asyncio.get_running_loop()
    tasks: list[asyncio.Task[Any]] = []

    async def on_message(message: Any) -> None:
        raise ValueError("listener failed")

    def parse_message_create(data: Any) -> None:
        # disnake's dispatch: the listener runs through _run_event, in a task named after the event.
        # The real parser needs a full message payload, its dispatch is what matters here.
        tasks.append(
            loop.create_task(client._run_event(on_message, "on_message", None), name="disnake: on_message")
        )

    client._connection.parsers["MESSAGE_CREATE"] = parse_message_create
    monitor = BotMonitor(client, token="test-token", endpoint=dash.endpoint)

    client._connection.parsers["MESSAGE_CREATE"]({"guild_id": "1200000000000000001"})
    await asyncio.gather(*tasks)
    await eventually(lambda: len(memory.spans) == 1)

    [span] = memory.spans

    assert span.name == "event message"
    assert span.status.status_code is StatusCode.ERROR
    # disnake still prints the error as it did without the monitor
    assert "listener failed" in capsys.readouterr().err

    monitor.destroy()
    assert "_run_event" not in client.__dict__
