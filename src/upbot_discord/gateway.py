from __future__ import annotations

from typing import Any, Callable, Optional

from .collectors.interactions import InteractionCollector
from .context import DiscordContext, current_context, snowflake
from .logger import logger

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
    ) -> None:
        self._client = client
        self._interactions = interactions
        self._events = events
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

        def parse_event(data: Any) -> Any:
            guild_id = snowflake(data.get("guild_id")) if isinstance(data, dict) else None

            if guild_id is None:
                return original(data)

            token = current_context.set(DiscordContext(guild_id=guild_id, type="event", name=name))

            try:
                return original(data)
            finally:
                current_context.reset(token)

        return parse_event
