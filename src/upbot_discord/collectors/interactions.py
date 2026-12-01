from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Callable, Optional

from ..context import DiscordContext, snowflake
from ..logger import logger
from ..tracing import InteractionSpan, Tracing
from .guild_issues import GuildIssueCollector
from .histogram import bucket_index, empty_buckets
from .rate_limits import error_code

#: Discord shows "The application did not respond" when nothing acknowledged it within 3 seconds.
ACK_DEADLINE = 3.0

#: Spans of interactions that never finish are closed after this delay.
SPAN_MAX_DURATION = 60.0

#: Interaction tokens stay valid for 15 minutes, follow-ups are matched to their interaction until then.
TOKEN_TTL = 15 * 60.0
MAX_TRACKED = 5_000

#: Distinct (type, name) pairs kept per report, the rest is grouped under OVERFLOW_NAME.
MAX_NAMES = 200
OVERFLOW_NAME = "(other)"
MAX_NAME_LENGTH = 100

# Raw Discord API values
_APPLICATION_COMMAND = 2
_MESSAGE_COMPONENT = 3
_AUTOCOMPLETE = 4
_MODAL_SUBMIT = 5
_BUTTON = 2
_SUBCOMMAND = 1
_SUBCOMMAND_GROUP = 2
_COMMAND_KINDS = {2: "user_context", 3: "message_context", 4: "primary_entry_point"}

#: Callback types answered later by a follow-up: deferred message and deferred update.
_DEFERRED_CALLBACKS = (5, 6)

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_HEX = re.compile(r"[0-9a-f]{16,}", re.IGNORECASE)
_DIGITS = re.compile(r"\d{4,}")


def default_normalize_custom_id(custom_id: str) -> str:
    """Groups dynamic custom IDs: IDs, snowflakes and UUIDs become `*`, e.g. `ticket:close:*`."""
    return _DIGITS.sub("*", _HEX.sub("*", _UUID.sub("*", custom_id)))


def _truncate(value: str) -> str:
    return value[:MAX_NAME_LENGTH]


class _Tracked:
    __slots__ = (
        "acknowledged",
        "awaiting_follow_up",
        "context",
        "deadline",
        "failed",
        "id",
        "kind",
        "name",
        "received_at",
        "span",
        "span_timer",
        "token",
    )

    def __init__(
        self, interaction_id: str, token: str, kind: str, name: str, context: DiscordContext
    ) -> None:
        self.id = interaction_id
        self.token = token
        self.kind = kind
        self.name = name
        self.context = context
        self.received_at = time.monotonic()
        self.acknowledged = False
        self.failed = False
        self.awaiting_follow_up = False
        self.span: Optional[InteractionSpan] = None
        self.deadline: Optional[asyncio.TimerHandle] = None
        self.span_timer: Optional[asyncio.TimerHandle] = None


class InteractionCollector:
    """
    Measures every interaction: calls, time to acknowledge, unanswered ones and failed responses.

    It sees each interaction when discord.py parses it, before any command or view runs, and its
    responses through the HTTP requests discord.py makes: the initial callback and the follow-ups.
    """

    def __init__(
        self,
        tracing: Optional[Tracing] = None,
        normalize_custom_id: Optional[Callable[[str], str]] = None,
        ack_deadline: float = ACK_DEADLINE,
    ) -> None:
        self.enabled = True
        #: Receives the failed responses, per guild.
        self.issues: Optional[GuildIssueCollector] = None
        self._tracing = tracing
        self._normalize_custom_id = normalize_custom_id or default_normalize_custom_id
        self._ack_deadline = ack_deadline
        self._aggregates: dict[tuple[str, str], dict[str, Any]] = {}
        self._by_id: dict[str, _Tracked] = {}
        self._by_token: dict[str, _Tracked] = {}

    # Gateway side

    def track(self, data: Any) -> Optional[_Tracked]:
        """Starts following an INTERACTION_CREATE payload. Returns None when it is not measured."""
        if not self.enabled or not isinstance(data, dict):
            return None

        classified = self.classify(data)
        interaction_id = snowflake(data.get("id"))
        token = data.get("token")

        if classified is None or interaction_id is None or not isinstance(token, str):
            return None

        kind, name = classified
        context = DiscordContext(
            guild_id=snowflake(data.get("guild_id")),
            type=kind,
            name=name,
            app_permissions=_bitfield(data.get("app_permissions")),
        )
        tracked = _Tracked(interaction_id, token, kind, name, context)
        self._aggregate(kind, name)["calls"] += 1
        self._forget_expired()
        self._by_id[interaction_id] = tracked
        self._by_token[token] = tracked

        loop = asyncio.get_running_loop()
        tracked.deadline = loop.call_later(self._ack_deadline, self._on_deadline, tracked)

        if self._tracing is not None:
            tracked.span = self._tracing.start(
                f"interaction {name}",
                {
                    "discord.interaction.type": kind,
                    "discord.interaction.name": name,
                    "discord.interaction.id": interaction_id,
                    "discord.guild.id": context.guild_id or "",
                },
            )

            if tracked.span is not None:
                tracked.span_timer = loop.call_later(SPAN_MAX_DURATION, self._end_span, tracked, None)

        return tracked

    # HTTP side

    def on_request_start(self, path: str, callback_id: Optional[str]) -> None:
        tracked = self._by_id.get(callback_id) if callback_id else None

        if tracked is None or tracked.acknowledged:
            return

        tracked.acknowledged = True

        if tracked.deadline is not None:
            tracked.deadline.cancel()

        latency = (time.monotonic() - tracked.received_at) * 1000
        aggregate = self._aggregate(tracked.kind, tracked.name)
        aggregate["latency_sum_ms"] += latency
        aggregate["latency_buckets"][bucket_index(latency)] += 1

    async def on_request_end(
        self,
        callback_id: Optional[str],
        token: Optional[str],
        response: Any,
        sent_type: Optional[int] = None,
    ) -> None:
        if callback_id is not None:
            tracked = self._by_id.get(callback_id)

            if tracked is None:
                return

            status = getattr(response, "status", 0)

            if status >= 400:
                await self._on_failure(tracked, await error_code(response, status))
                return

            # Sent back by Discord when discord.py asks for it, else read from the request body
            callback_type = await self._callback_type(response)

            if (callback_type if callback_type is not None else sent_type) in _DEFERRED_CALLBACKS:
                tracked.awaiting_follow_up = True
            else:
                self._end_span(tracked, None)

            return

        tracked = self._by_token.get(token) if token else None

        if tracked is None:
            return

        status = getattr(response, "status", 0)

        if status >= 400:
            await self._on_failure(tracked, await error_code(response, status))
        elif tracked.awaiting_follow_up:
            tracked.awaiting_follow_up = False
            self._end_span(tracked, None)

    async def on_request_exception(
        self, callback_id: Optional[str], token: Optional[str], error: Any
    ) -> None:
        tracked = self._by_id.get(callback_id) if callback_id else None

        if tracked is None and token:
            tracked = self._by_token.get(token)

        if tracked is not None:
            await self._on_failure(tracked, "unknown", error)

    # Reports

    def snapshot(self) -> list[dict[str, Any]]:
        aggregates = list(self._aggregates.values())
        self._aggregates = {}

        return aggregates

    def restore(self, aggregates: list[dict[str, Any]]) -> None:
        """Puts back metrics that could not be sent, they go out with the next report."""
        for item in aggregates:
            target = self._aggregate(item["type"], item["name"])
            target["calls"] += item["calls"]
            target["errors"] += item["errors"]
            target["unanswered"] += item["unanswered"]
            target["latency_sum_ms"] += item["latency_sum_ms"]

            for index, count in enumerate(item["latency_buckets"]):
                target["latency_buckets"][index] += count

            for code, count in item["error_codes"].items():
                target["error_codes"][code] = target["error_codes"].get(code, 0) + count

    def close(self) -> None:
        for tracked in list(self._by_id.values()):
            self._forget(tracked)
            self._end_span(tracked, None)

    # Classification

    def classify(self, data: dict[str, Any]) -> Optional[tuple[str, str]]:
        kind = data.get("type")
        inner = data.get("data") if isinstance(data.get("data"), dict) else {}

        if kind == _APPLICATION_COMMAND:
            command_kind = _COMMAND_KINDS.get(inner.get("type"), "chat_input")

            return command_kind, _command_path(inner, chat_input=command_kind == "chat_input")

        if kind == _AUTOCOMPLETE:
            return "autocomplete", _command_path(inner, chat_input=True)

        if kind == _MESSAGE_COMPONENT:
            component = "button" if inner.get("component_type") == _BUTTON else "select_menu"

            return component, self._custom_id_name(inner.get("custom_id"))

        if kind == _MODAL_SUBMIT:
            return "modal", self._custom_id_name(inner.get("custom_id"))

        return None

    def _custom_id_name(self, custom_id: Any) -> str:
        if not isinstance(custom_id, str) or not custom_id:
            return "unknown"

        try:
            return _truncate(self._normalize_custom_id(custom_id)) or "unknown"
        except Exception:
            return _truncate(default_normalize_custom_id(custom_id))

    # Internals

    def _on_deadline(self, tracked: _Tracked) -> None:
        if tracked.acknowledged:
            return

        self._aggregate(tracked.kind, tracked.name)["unanswered"] += 1
        self._end_span(tracked, TimeoutError(f"Interaction not acknowledged within {self._ack_deadline:g}s"))

    async def _on_failure(self, tracked: _Tracked, code: str, error: Optional[object] = None) -> None:
        aggregate = self._aggregate(tracked.kind, tracked.name)
        codes = aggregate["error_codes"]

        if code in codes or len(codes) < 30:
            codes[code] = codes.get(code, 0) + 1

        if self.issues is not None:
            self.issues.record(tracked.context, "interaction response", code)

        if not tracked.failed:
            tracked.failed = True
            aggregate["errors"] += 1

        self._end_span(tracked, error or f"Discord API error {code}")

    @staticmethod
    async def _callback_type(response: Any) -> Optional[int]:
        """discord.py asks for the callback response (with_response=1), it holds the callback type."""
        if getattr(response, "status", 0) != 200:
            return None

        try:
            body = await response.json(content_type=None)
        except Exception:
            return None

        resource = body.get("resource") if isinstance(body, dict) else None
        callback_type = resource.get("type") if isinstance(resource, dict) else None

        return callback_type if isinstance(callback_type, int) else None

    def _end_span(self, tracked: _Tracked, error: Optional[object]) -> None:
        if tracked.span_timer is not None:
            tracked.span_timer.cancel()
            tracked.span_timer = None

        if tracked.span is not None:
            try:
                tracked.span.end(error)
            except Exception:  # pragma: no cover, a broken tracer must not break the bot
                logger.debug("Failed to end an interaction span", exc_info=True)

    def _forget(self, tracked: _Tracked) -> None:
        if tracked.deadline is not None:
            tracked.deadline.cancel()

        self._by_id.pop(tracked.id, None)
        self._by_token.pop(tracked.token, None)

    def _forget_expired(self) -> None:
        now = time.monotonic()

        # Oldest first: dicts keep insertion order, only the expired ones at the front are read
        while self._by_id:
            tracked = next(iter(self._by_id.values()))

            if now - tracked.received_at < TOKEN_TTL and len(self._by_id) < MAX_TRACKED:
                break

            self._forget(tracked)
            self._end_span(tracked, None)

    def _aggregate(self, kind: str, name: str) -> dict[str, Any]:
        key = (kind, name)
        aggregate = self._aggregates.get(key)

        if aggregate is None and len(self._aggregates) >= MAX_NAMES:
            key = (kind, OVERFLOW_NAME)
            name = OVERFLOW_NAME
            aggregate = self._aggregates.get(key)

        if aggregate is None:
            aggregate = {
                "type": kind,
                "name": name,
                "calls": 0,
                "errors": 0,
                "unanswered": 0,
                "latency_sum_ms": 0.0,
                "latency_buckets": empty_buckets(),
                "error_codes": {},
            }
            self._aggregates[key] = aggregate

        return aggregate


def _command_path(inner: dict[str, Any], chat_input: bool) -> str:
    name = inner.get("name") if isinstance(inner.get("name"), str) else "unknown"

    if not chat_input:
        return _truncate(name)

    parts = [name]
    options = inner.get("options") if isinstance(inner.get("options"), list) else []
    first = options[0] if options and isinstance(options[0], dict) else None

    if first is not None and first.get("type") == _SUBCOMMAND_GROUP:
        parts.append(str(first.get("name")))
        nested = first.get("options") if isinstance(first.get("options"), list) else []

        if nested and isinstance(nested[0], dict) and nested[0].get("type") == _SUBCOMMAND:
            parts.append(str(nested[0].get("name")))
    elif first is not None and first.get("type") == _SUBCOMMAND:
        parts.append(str(first.get("name")))

    return _truncate("/" + " ".join(parts))


def _bitfield(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value.isdigit() else None
