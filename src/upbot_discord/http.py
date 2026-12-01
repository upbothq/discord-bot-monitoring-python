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
        """Adds the callbacks to the trace configuration of the client, before it logs in."""
        http = getattr(client, "http", None)

        if http is None or not hasattr(http, "http_trace"):
            logger.warning(
                "This discord.py version has no http_trace, interactions and rate limits are not measured"
            )
            return False

        if getattr(client, "user", None) is not None:
            logger.warning(
                "BotMonitor was created after the client logged in: interactions and rate limits are not "
                "measured, create it before client.start() or client.run()"
            )
            return False

        trace = http.http_trace

        if trace is None:
            import aiohttp

            trace = aiohttp.TraceConfig()
            http.http_trace = trace

        if trace.on_request_start.frozen:
            logger.warning(
                "The http_trace of the client is already in use by a session, it cannot be extended"
            )
            return False

        trace.on_request_start.append(self._on_request_start)
        trace.on_request_end.append(self._on_request_end)
        trace.on_request_exception.append(self._on_request_exception)

        return True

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
