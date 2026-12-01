from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Optional

from ._version import __version__
from .logger import logger


class InteractionSpan:
    """A root span the listeners of an interaction run in, so database and HTTP spans attach to it."""

    def __init__(self, api: Any, span: Any) -> None:
        self._api = api
        self._span = span
        self._ended = False

    def attach(self) -> object:
        context = self._api.trace.set_span_in_context(self._span, self._api.context.Context())

        return self._api.context.attach(context)

    def detach(self, token: object) -> None:
        self._api.context.detach(token)

    def rename(self, name: str) -> None:
        self._span.update_name(name)

    def set_attribute(self, key: str, value: str) -> None:
        self._span.set_attribute(key, value)

    def end(self, error: Optional[object] = None) -> None:
        if self._ended:
            return

        self._ended = True

        if error is not None:
            self._span.set_status(self._api.trace.Status(self._api.trace.StatusCode.ERROR, str(error)))

            if isinstance(error, BaseException):
                self._span.record_exception(error)

        self._span.end()


class _Api:
    def __init__(self) -> None:
        from opentelemetry import context, trace

        self.context = context
        self.trace = trace


class Tracing:
    """
    Optional OpenTelemetry support. Nothing happens unless the bot installed `opentelemetry-api` and
    set a tracer provider (`upbot_discord.otel.start_tracing()` or its own).
    """

    def __init__(self) -> None:
        self._api: Optional[_Api] = None
        self._tracer: Any = None

        try:
            self._api = _Api()
        except ImportError:
            logger.debug("opentelemetry-api is not installed, interactions are not traced")

    @property
    def available(self) -> bool:
        """Whether opentelemetry-api is installed: spans may be recorded."""
        return self._api is not None

    def start(self, name: str, attributes: dict[str, Any]) -> Optional[InteractionSpan]:
        api = self._api

        if api is None:
            return None

        if self._tracer is None:
            # Read lazily: the provider may be set after the monitor is created
            self._tracer = api.trace.get_tracer("upbot-discord-bot-monitoring", __version__)

        # Every interaction starts its own trace, whatever context the gateway message ran in
        span = self._tracer.start_span(
            name,
            context=api.context.Context(),
            kind=api.trace.SpanKind.SERVER,
            attributes=attributes,
        )

        if not span.is_recording():
            return None

        return InteractionSpan(api, span)

    @contextmanager
    def untraced(self) -> Iterator[None]:
        """Keeps the reports of this library out of the bot's traces (aiohttp is instrumented)."""
        api = self._api

        if api is None:
            yield
            return

        context = api.context.get_current()

        for name in ("_SUPPRESS_INSTRUMENTATION_KEY", "_SUPPRESS_HTTP_INSTRUMENTATION_KEY"):
            key = getattr(api.context, name, None)

            if key is not None:
                context = api.context.set_value(key, True, context)

        token = api.context.attach(context)

        try:
            yield
        finally:
            api.context.detach(token)
