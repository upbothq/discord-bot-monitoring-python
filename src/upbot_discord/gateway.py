from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

from .collectors.interactions import InteractionCollector
from .context import DiscordContext, current_context, snowflake
from .logger import logger
from .tracing import InteractionSpan, Tracing

#: Spans of events whose listeners never finish are closed after this delay.
EVENT_SPAN_MAX_DURATION = 60.0

#: discord.py and disnake name the task of each listener after its event: "discord.py: on_message".
_LISTENER_TASK_PREFIXES = ("discord.py: on_", "disnake: on_")

#: Gateway events left out: interactions have their own context, the others carry no guild work
#: worth attributing or are too frequent to be worth the wrapper.
IGNORED_EVENTS = frozenset(
    {
        "INTERACTION_CREATE",
        "READY",
        "RESUMED",
        "PRESENCE_UPDATE",
        "TYPING_START",
        "GUILD_MEMBERS_CHUNK",
        "VOICE_SERVER_UPDATE",
    }
)

#: discord.py event names of the most common gateway events, the others keep their gateway name.
EVENT_NAMES = {
    "MESSAGE_CREATE": "message",
    "MESSAGE_UPDATE": "message_edit",
    "MESSAGE_DELETE": "message_delete",
    "MESSAGE_DELETE_BULK": "bulk_message_delete",
    "MESSAGE_REACTION_ADD": "reaction_add",
    "MESSAGE_REACTION_REMOVE": "reaction_remove",
    "GUILD_MEMBER_ADD": "member_join",
    "GUILD_MEMBER_REMOVE": "member_remove",
    "GUILD_MEMBER_UPDATE": "member_update",
    "GUILD_CREATE": "guild_join",
    "GUILD_DELETE": "guild_remove",
    "VOICE_STATE_UPDATE": "voice_state_update",
}

Parser = Callable[[Any], Any]


class GatewayHooks:
    """
    Runs each gateway event parser of discord.py in a context naming the guild and the command or
    event. Every task discord.py creates while parsing (listeners, app commands, views, modals)
    copies that context, so the REST calls they make are attributed to them.

    discord.py has no public hook before its parsers: this wraps the entries of the parser table of
    the client's connection state, which has kept the same shape since discord.py 1.0.
    """

    def __init__(
        self,
        client: Any,
        interactions: Optional[InteractionCollector],
        events: bool,
        on_ready: Callable[[], None],
        tracing: Optional[Tracing] = None,
    ) -> None:
        self._client = client
        self._interactions = interactions
        self._events = events
        # Event spans cost a task factory swap per event: only when OpenTelemetry is there
        self._tracing = tracing if tracing is not None and tracing.available else None
        self._on_ready = on_ready
        self._originals: dict[str, Parser] = {}
        self._parsers: Optional[dict[str, Parser]] = None

    def register(self) -> bool:
        state = getattr(self._client, "_connection", None)
        parsers = getattr(state, "parsers", None)

        if not isinstance(parsers, dict):
            logger.warning(
                "This discord.py version has no parser table, interactions and guild errors are not measured"
            )
            return False

        self._parsers = parsers

        for event, parser in list(parsers.items()):
            if not callable(parser) or getattr(parser, "__upbot_original__", None) is not None:
                continue

            if event == "INTERACTION_CREATE":
                wrapper = self._wrap_interaction(parser)
            elif event == "READY":
                wrapper = self._wrap_ready(parser)
            elif self._events and event not in IGNORED_EVENTS:
                wrapper = self._wrap_event(event, parser)
            else:
                continue

            wrapper.__upbot_original__ = parser  # type: ignore[attr-defined]
            self._originals[event] = parser
            parsers[event] = wrapper

        return True

    def unregister(self) -> None:
        parsers = self._parsers

        if parsers is None:
            return

        for event, original in self._originals.items():
            # Another library may have wrapped the parser after us, leave its wrapper in place then
            if getattr(parsers.get(event), "__upbot_original__", None) is original:
                parsers[event] = original

        self._originals.clear()

    def _wrap_ready(self, original: Parser) -> Parser:
        on_ready = self._on_ready

        def parse_ready(data: Any) -> Any:
            try:
                return original(data)
            finally:
                on_ready()

        return parse_ready

    def _wrap_interaction(self, original: Parser) -> Parser:
        interactions = self._interactions

        def parse_interaction_create(data: Any) -> Any:
            tracked = None

            try:
                tracked = interactions.track(data) if interactions is not None else None
            except Exception:
                logger.debug("Failed to track an interaction", exc_info=True)

            if tracked is None:
                return original(data)

            token = current_context.set(tracked.context)
            span_token = tracked.span.attach() if tracked.span is not None else None

            try:
                return original(data)
            finally:
                if span_token is not None and tracked.span is not None:
                    tracked.span.detach(span_token)

                current_context.reset(token)

        return parse_interaction_create

    def _wrap_event(self, event: str, original: Parser) -> Parser:
        name = EVENT_NAMES.get(event, event.lower())
        tracing = self._tracing

        def parse_event(data: Any) -> Any:
            guild_id = snowflake(data.get("guild_id")) if isinstance(data, dict) else None
            trace = _EventTrace(tracing, name, guild_id) if tracing is not None else None

            if guild_id is None and trace is None:
                return original(data)

            token = (
                current_context.set(DiscordContext(guild_id=guild_id, type="event", name=name))
                if guild_id is not None
                else None
            )
            restore = trace.install() if trace is not None else None

            try:
                return original(data)
            finally:
                if restore is not None and trace is not None:
                    restore()
                    trace.finish()

                if token is not None:
                    current_context.reset(token)

        return parse_event


class _EventTrace:
    """
    The span of one gateway event, around the listeners discord.py starts for it. discord.py starts
    each listener as a task while it parses the event: the task factory of the loop is swapped for
    that synchronous parse only, opens the span with the first task, so every task copies it, and
    the span ends once they all finished. Events nobody listens to start no task and get no span.
    """

    def __init__(self, tracing: Tracing, name: str, guild_id: Optional[str]) -> None:
        self._tracing = tracing
        self._name = name
        self._guild_id = guild_id
        self._span: Optional[InteractionSpan] = None
        self._token: Optional[object] = None
        self._started = False
        self._tasks: list[asyncio.Future[Any]] = []

    def install(self) -> Optional[Callable[[], None]]:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None

        previous = loop.get_task_factory()

        def factory(loop: asyncio.AbstractEventLoop, coro: Any, **kwargs: Any) -> asyncio.Future[Any]:
            self._start()
            task = (
                previous(loop, coro, **kwargs)
                if previous is not None
                else asyncio.Task(coro, loop=loop, **kwargs)
            )
            self._tasks.append(task)

            return task

        loop.set_task_factory(factory)

        def restore() -> None:
            # Another library may have set its own factory meanwhile, it stays then
            if loop.get_task_factory() is factory:
                loop.set_task_factory(previous)

        return restore

    def _start(self) -> None:
        if self._started:
            return

        self._started = True

        try:
            self._span = self._tracing.start(
                f"event {self._name}",
                {"discord.event.name": self._name, "discord.guild.id": self._guild_id or ""},
            )
            self._token = self._span.attach() if self._span is not None else None
        except Exception:  # pragma: no cover, a broken tracer must not break the bot
            logger.debug("Failed to start an event span", exc_info=True)

    def finish(self) -> None:
        span = self._span

        if span is None:
            return

        if self._token is not None:
            span.detach(self._token)

        # The listener tasks carry the discord.py name of the event: "message" for MESSAGE_CREATE
        for task in self._tasks:
            get_name = getattr(task, "get_name", None)
            task_name = get_name() if get_name is not None else ""

            prefix = next(
                (prefix for prefix in _LISTENER_TASK_PREFIXES if task_name.startswith(prefix)), None
            )

            if prefix is not None:
                event = task_name[len(prefix) :]
                span.rename(f"event {event}")
                span.set_attribute("discord.event.name", event)
                break

        pending = [task for task in self._tasks if not task.done()]

        if not pending:
            span.end()
            return

        remaining = len(pending)
        timer = asyncio.get_running_loop().call_later(EVENT_SPAN_MAX_DURATION, span.end)

        def on_done(_: asyncio.Future[Any]) -> None:
            nonlocal remaining
            remaining -= 1

            if remaining == 0:
                timer.cancel()
                span.end()

        for task in pending:
            task.add_done_callback(on_done)
