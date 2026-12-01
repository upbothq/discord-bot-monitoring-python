from __future__ import annotations

import logging
from typing import Any

#: Where discord.py logs the exceptions it catches in listeners, commands, views and modals.
#: These run in the task of their event or interaction, so the current span is theirs.
SWALLOWED_ERROR_LOGGERS = (
    "discord.client",
    "discord.app_commands.tree",
    "discord.ext.commands.bot",
    "discord.ui.view",
    "discord.ui.modal",
)


class SpanErrorFilter(logging.Filter):
    """
    Marks the current span as failed when discord.py logs an exception it caught: a listener, a
    command, a view or a modal raised, and discord.py only logged it instead of letting it fail
    its task. A filter, not a handler: it never changes where the bot's logs go, and it lets every
    record through.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        error = record.exc_info[1] if record.exc_info else None

        if isinstance(error, BaseException):
            try:
                from opentelemetry import trace

                span = trace.get_current_span()

                if span.is_recording():
                    span.record_exception(error)
                    span.set_status(trace.Status(trace.StatusCode.ERROR, str(error) or type(error).__name__))
            except Exception:  # pragma: no cover, a broken tracer must not break the bot's logs
                pass

        return True


class SpanErrors:
    """Adds the filter to the loggers of discord.py, and removes it."""

    def __init__(self) -> None:
        self._filter = SpanErrorFilter()
        self._loggers: list[Any] = []

    def register(self) -> None:
        for name in SWALLOWED_ERROR_LOGGERS:
            target = logging.getLogger(name)
            target.addFilter(self._filter)
            self._loggers.append(target)

    def unregister(self) -> None:
        for target in self._loggers:
            target.removeFilter(self._filter)

        self._loggers.clear()
