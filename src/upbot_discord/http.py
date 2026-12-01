from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any, Callable, Optional

from .collectors.interactions import InteractionCollector
from .collectors.rate_limits import RateLimitCollector
from .logger import logger
from .routes import api_path, interaction_callback, normalize_route, webhook_token

_MISSING = object()

#: The callback type is the first "type" of an interaction response body, JSON or multipart.
_CALLBACK_TYPE = re.compile(rb'"type"\s*:\s*(\d+)')


class HttpObserver:
    """
    Follows the REST requests of the Discord library through aiohttp trace configurations:
    interaction responses, rate limits and invalid requests. Every callback swallows its own
    errors, the requests of the bot are never affected.

    discord.py takes a trace configuration since 2.0 (`http_trace`) and hands it to the session it
    opens at login. disnake takes none: the monitor joins its session once it is open.
    """

    def __init__(
        self,
        interactions: Optional[InteractionCollector],
        rate_limits: Optional[RateLimitCollector],
        on_first_request: Callable[[], None],
    ) -> None:
        self._interactions = interactions
        self._rate_limits = rate_limits
        self._on_first_request = on_first_request
        self._http: Any = None
        self.attached = False

    def attach(self, client: Any) -> bool:
        """Follows the requests of the client, or waits for its session when it has none yet."""
        http = getattr(client, "http", None)
        self._http = http

        if http is None:
            logger.warning("The client has no HTTP client, interactions and rate limits are not measured")
            return False

        import aiohttp

        trace = getattr(http, "http_trace", _MISSING)
        # The session opens with the login. Not client.user: disnake sets it to a sentinel, not None
        logged_in = isinstance(getattr(http, "_HTTPClient__session", None), aiohttp.ClientSession)

        if trace is not _MISSING and not logged_in and (trace is None or not trace.on_request_start.frozen):
            # Before the login: discord.py hands this trace configuration to the session it opens
            if trace is None:
                trace = aiohttp.TraceConfig()
                http.http_trace = trace

            self._add_callbacks(trace)
            self.attached = True

            return True

        # disnake before its login: its session opens with the login, joined on the first event
        return self.attach_to_session(warn=logged_in)

    def attach_to_session(self, warn: bool = True) -> bool:
        """
        Joins the open session of the library: after the login with discord.py (setup_hook,
        on_ready), always with disnake. aiohttp reads the trace configurations of a session on every
        request, so one added to its list sees every request after it. Both attributes are
        private: without them the monitor only misses the REST metrics.
        """
        if self.attached or self._http is None:
            return self.attached

        import aiohttp

        session = getattr(self._http, "_HTTPClient__session", None)
        configs = getattr(session, "_trace_configs", None)

        if not isinstance(session, aiohttp.ClientSession) or session.closed or not isinstance(configs, list):
            if warn:
                logger.warning(
                    "The HTTP session of the client is out of reach: "
                    "interactions and rate limits are not measured"
                )

            return False

        trace = aiohttp.TraceConfig()
        self._add_callbacks(trace)
        trace.freeze()
        configs.append(trace)
        self.attached = True
        logger.debug("Joined the HTTP session the library opened")

        return True

    def _add_callbacks(self, trace: Any) -> None:
        trace.on_request_start.append(self._on_request_start)
        trace.on_request_chunk_sent.append(self._on_request_chunk_sent)
        trace.on_request_end.append(self._on_request_end)
        trace.on_request_exception.append(self._on_request_exception)

    @staticmethod
    def _request(
        ctx: SimpleNamespace, params: Any
    ) -> Optional[tuple[str, str, Optional[str], Optional[str]]]:
        request = getattr(ctx, "upbot_request", None)

        if request is not None:
            return request

        path = api_path(params.url)

        if path is None:
            return None

        return path, normalize_route(path), interaction_callback(path), webhook_token(path)

    async def _on_request_start(self, session: Any, ctx: SimpleNamespace, params: Any) -> None:
        try:
            self._on_first_request()
            request = self._request(ctx, params)
            ctx.upbot_request = request

            if request is not None and self._interactions is not None:
                self._interactions.on_request_start(request[0], request[2])
        except Exception:
            logger.debug("Failed to observe a request start", exc_info=True)

    async def _on_request_chunk_sent(self, session: Any, ctx: SimpleNamespace, params: Any) -> None:
        """
        The type of an interaction response, from its body: disnake does not ask Discord to send it
        back like discord.py does, and a deferred response is only known from it.
        """
        try:
            request = getattr(ctx, "upbot_request", None)

            if request is None or request[2] is None or getattr(ctx, "upbot_callback_type", None) is not None:
                return

            match = _CALLBACK_TYPE.search(bytes(params.chunk[:4096]))

            if match is not None:
                ctx.upbot_callback_type = int(match.group(1))
        except Exception:
            logger.debug("Failed to read an interaction response body", exc_info=True)

    async def _on_request_end(self, session: Any, ctx: SimpleNamespace, params: Any) -> None:
        try:
            request = self._request(ctx, params)

            if request is None:
                return

            _, route, callback_id, token = request

            if self._interactions is not None:
                await self._interactions.on_request_end(
                    callback_id, token, params.response, getattr(ctx, "upbot_callback_type", None)
                )

            if self._rate_limits is not None:
                await self._rate_limits.on_response(params.method, route, params.response)
        except Exception:
            logger.debug("Failed to observe a response", exc_info=True)

    async def _on_request_exception(self, session: Any, ctx: SimpleNamespace, params: Any) -> None:
        try:
            request = self._request(ctx, params)

            if request is not None and self._interactions is not None:
                await self._interactions.on_request_exception(request[2], request[3], params.exception)
        except Exception:
            logger.debug("Failed to observe a failed request", exc_info=True)
