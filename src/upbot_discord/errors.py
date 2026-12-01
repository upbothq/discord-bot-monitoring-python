from __future__ import annotations

import logging
from typing import Any, Optional

#: Where discord.py logs the exceptions it catches in listeners, commands, views and modals.
#: These run in the task of their event or interaction, so the current span is theirs.
SWALLOWED_ERROR_LOGGERS = (
    "discord.client",
    "discord.app_commands.tree",
    "discord.ext.commands.bot",
    "discord.ui.view",
    "discord.ui.modal",
)

#: Set on an exception once recorded, so the logged one and the raised one count once.
_RECORDED = "__upbot_recorded__"


def fail_current_span(error: BaseException) -> None:
    """Marks the span of the running event or interaction as failed by this exception."""
    if getattr(error, _RECORDED, False):
        return

    try:
        from opentelemetry import trace

        span = trace.get_current_span()

        if span.is_recording():
            span.record_exception(error)
            span.set_status(trace.Status(trace.StatusCode.ERROR, str(error) or type(error).__name__))

        setattr(error, _RECORDED, True)
    except Exception:  # pragma: no cover, a broken tracer must not break the bot
        pass


class SpanErrorFilter(logging.Filter):
    """
    Marks the current span as failed when discord.py logs an exception it caught: a command, a
    view or a modal raised, and discord.py only logged it instead of letting it fail its task. A
    filter, not a handler: it never changes where the bot's logs go, and lets every record through.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        error = record.exc_info[1] if record.exc_info else None

        if isinstance(error, BaseException):
            fail_current_span(error)

        return True


class SpanErrors:
    """
    Fails the spans of listeners and commands that raise. Event listeners run through `_run_event`
    of the client, in discord.py and disnake alike: it catches the exception and hands it to
    `on_error`, which disnake prints instead of logging. Wrapping it sees the exception first,
    whatever `on_error` does. The other errors are read from the logs of discord.py.
    """

    def __init__(self, client: Any) -> None:
        self._client = client
        self._filter = SpanErrorFilter()
        self._loggers: list[Any] = []
        self._run_event: Optional[Any] = None

    def register(self) -> None:
        for name in SWALLOWED_ERROR_LOGGERS:
            target = logging.getLogger(name)
            target.addFilter(self._filter)
            self._loggers.append(target)

        original = getattr(self._client, "_run_event", None)

        if original is None or not callable(original):
            return

        async def _run_event(coro: Any, event_name: str, *args: Any, **kwargs: Any) -> Any:
            async def listener(*listener_args: Any, **listener_kwargs: Any) -> Any:
                try:
                    return await coro(*listener_args, **listener_kwargs)
                except Exception as error:
                    fail_current_span(error)
                    raise

            return await original(listener, event_name, *args, **kwargs)

        _run_event.__upbot_original__ = original  # type: ignore[attr-defined]
        self._client._run_event = _run_event
        self._run_event = _run_event

    def unregister(self) -> None:
        for target in self._loggers:
            target.removeFilter(self._filter)

        self._loggers.clear()

        # Another library may have wrapped it after us, leave its wrapper in place then
        if self._run_event is not None and self._client.__dict__.get("_run_event") is self._run_event:
            del self._client.__dict__["_run_event"]

        self._run_event = None
