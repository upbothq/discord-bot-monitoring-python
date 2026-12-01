from __future__ import annotations

from typing import Any, Optional

from ..context import current_context
from ..logger import logger
from .guild_issues import GuildIssueCollector

MAX_ROUTES = 200


async def error_code(response: Any, status: int) -> str:
    """Discord error code of a failed response (50013…), or its HTTP status when the body has none."""
    try:
        # aiohttp keeps the body once read, discord.py still reads it as usual afterwards
        body = await response.json(content_type=None)
    except Exception:
        return str(status)

    code = body.get("code") if isinstance(body, dict) else None

    return str(code) if isinstance(code, int) and code > 0 else str(status)


def _float_header(headers: Any, name: str) -> Optional[float]:
    try:
        return float(headers.get(name))
    except (TypeError, ValueError):
        return None


class RateLimitCollector:
    """
    Counts the rate limits per route and the invalid requests (401, 403 and non-shared 429) that
    Cloudflare bans an IP for when they reach 10 000 in 10 minutes.

    A rate limit is a 429 Discord answered, or a bucket the response says is exhausted: discord.py
    then sleeps until the bucket resets before the request returns, which is the wait discord.js
    reports with its rateLimited event.
    """

    def __init__(self) -> None:
        self.enabled = True
        #: Receives the 403 responses made while handling a command or an event, per guild.
        self.issues: Optional[GuildIssueCollector] = None
        self._routes: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._invalid_requests = 0

    async def on_response(self, method: str, route: str, response: Any) -> None:
        status = getattr(response, "status", 0)
        headers = getattr(response, "headers", {}) or {}

        if status < 400:
            self._record_exhausted_bucket(method, route, headers)
            return

        if status not in (401, 403, 429):
            return

        scope = headers.get("X-RateLimit-Scope")

        if status == 429 and self.enabled:
            is_global = str(headers.get("X-RateLimit-Global", "")).lower() == "true" or scope == "global"
            retry_after = _float_header(headers, "X-RateLimit-Reset-After")

            if retry_after is None:
                retry_after = _float_header(headers, "Retry-After") or 0.0

            entry = self._entry(
                "global" if is_global else route,
                method.upper(),
                scope or ("global" if is_global else "user"),
                is_global,
            )
            entry["hits"] += 1
            entry["max_retry_after_ms"] = max(entry["max_retry_after_ms"], round(retry_after * 1000))
            logger.debug("Rate limited on %s %s for %.2fs", method, route, retry_after)

        # Shared rate limits (per resource, not per bot) do not count towards the ban
        if self.enabled and not (status == 429 and scope == "shared"):
            self._invalid_requests += 1

        if status == 403:
            await self._record_issue(method, route, response)

    def _record_exhausted_bucket(self, method: str, route: str, headers: Any) -> None:
        """The last request a bucket allows: discord.py waits for its reset before going on."""
        if not self.enabled or headers.get("X-RateLimit-Remaining") != "0":
            return

        reset_after = _float_header(headers, "X-RateLimit-Reset-After")

        if not reset_after or reset_after <= 0:
            return

        entry = self._entry(route, method.upper(), "user", False)
        entry["hits"] += 1
        entry["max_retry_after_ms"] = max(entry["max_retry_after_ms"], round(reset_after * 1000))
        logger.debug("Bucket of %s %s exhausted, discord.py waits %.2fs", method, route, reset_after)

    async def _record_issue(self, method: str, route: str, response: Any) -> None:
        """A 403 is a missing permission or access in a guild: attribute it to the command or event."""
        context = current_context.get()

        if self.issues is None or context is None or not context.guild_id:
            return

        if route.startswith("/interactions/") or route.startswith("/webhooks/"):
            # Responses to interactions are reported as "interaction response" by their collector
            return

        self.issues.record(context, f"{method.upper()} {route}", await error_code(response, 403))

    def snapshot(self) -> tuple[list[dict[str, Any]], int]:
        snapshot = (list(self._routes.values()), self._invalid_requests)
        self._routes = {}
        self._invalid_requests = 0

        return snapshot

    def restore(self, rate_limits: list[dict[str, Any]], invalid_requests: int) -> None:
        self._invalid_requests += invalid_requests

        for item in rate_limits:
            target = self._entry(item["route"], item["method"], item["scope"], item["global"])
            target["hits"] += item["hits"]
            target["max_retry_after_ms"] = max(target["max_retry_after_ms"], item["max_retry_after_ms"])

    def _entry(self, route: str, method: str, scope: str, is_global: bool) -> dict[str, Any]:
        key = (method, route, scope)

        if key not in self._routes and len(self._routes) >= MAX_ROUTES:
            route = "(other)"
            key = (method, route, scope)

        entry = self._routes.get(key)

        if entry is None:
            entry = {
                "route": route[:200],
                "method": method[:10],
                "scope": scope[:10],
                "global": is_global,
                "hits": 0,
                "max_retry_after_ms": 0,
            }
            self._routes[key] = entry

        return entry
