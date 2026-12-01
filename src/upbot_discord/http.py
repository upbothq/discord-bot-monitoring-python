from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable, Optional

from .collectors.interactions import InteractionCollector
from .collectors.rate_limits import RateLimitCollector
from .logger import logger
from .routes import api_path, interaction_callback, normalize_route, webhook_token


class HttpObserver:
    """
    Follows the REST requests of discord.py through `http_trace`, the aiohttp trace configuration
    discord.py takes since 2.0: interaction responses, 429s and invalid requests. Every callback
    swallows its own errors, the requests of the bot are never affected.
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

    def attach(self, client: Any) -> bool:
        """Follows the requests of the client: through http_trace before its login, its session after."""
        http = getattr(client, "http", None)

        if http is None or not hasattr(http, "http_trace"):
            logger.warning(
                "This discord.py version has no http_trace, interactions and rate limits are not measured"
            )
            return False

        import aiohttp

        trace = http.http_trace

        if getattr(client, "user", None) is None and (trace is None or not trace.on_request_start.frozen):
            # Before the login: discord.py hands this trace configuration to the session it opens
            if trace is None:
                trace = aiohttp.TraceConfig()
                http.http_trace = trace

            self._add_callbacks(trace)

            return True

        return self._attach_to_session(http)

    def _attach_to_session(self, http: Any) -> bool:
        """
        Created after the login, in setup_hook or on_ready: the session of discord.py is already
        open. aiohttp reads the trace configurations of a session on every request, so one added to
        its list still sees every request after it. Both attributes are private: without them the
        monitor only misses the REST metrics.
        """
        import aiohttp

        session = getattr(http, "_HTTPClient__session", None)
        configs = getattr(session, "_trace_configs", None)

        if not isinstance(session, aiohttp.ClientSession) or session.closed or not isinstance(configs, list):
            logger.warning(
                "BotMonitor was created after the client logged in and its HTTP session is out of reach: "
                "interactions and rate limits are not measured, create it before client.start()"
            )
            return False

        trace = aiohttp.TraceConfig()
        self._add_callbacks(trace)
        trace.freeze()
        configs.append(trace)
        logger.debug("Attached to the HTTP session discord.py already opened")

        return True

    def _add_callbacks(self, trace: Any) -> None:
        trace.on_request_start.append(self._on_request_start)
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

    async def _on_request_end(self, session: Any, ctx: SimpleNamespace, params: Any) -> None:
        try:
            request = self._request(ctx, params)

            if request is None:
                return

            _, route, callback_id, token = request

            if self._interactions is not None:
                await self._interactions.on_request_end(callback_id, token, params.response)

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
