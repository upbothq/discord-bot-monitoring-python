from __future__ import annotations

from typing import Any, Optional

from ..context import DiscordContext

#: Distinct (guild, source, route, code) entries kept per report, the rest is dropped.
MAX_ISSUES = 500


class GuildIssueCollector:
    """
    Counts Discord API errors per guild and per command or event, e.g. a 50013 Missing Permissions
    on POST /channels/:id/messages during /ticket, with the permissions the bot had there.
    """

    def __init__(self) -> None:
        self._issues: dict[tuple[str, ...], dict[str, Any]] = {}

    def record(self, context: Optional[DiscordContext], route: str, code: str) -> None:
        if context is None or not context.guild_id:
            return

        key = (context.guild_id, context.type, context.name, route, code)
        issue = self._issues.get(key)

        if issue is None:
            if len(self._issues) >= MAX_ISSUES:
                return

            issue = {
                "guild_id": context.guild_id,
                "type": context.type,
                "name": context.name,
                "route": route,
                "code": code,
                "count": 0,
                "app_permissions": context.app_permissions,
            }
            self._issues[key] = issue

        issue["count"] += 1

    def snapshot(self) -> list[dict[str, Any]]:
        issues = list(self._issues.values())
        self._issues = {}

        return issues

    def restore(self, issues: list[dict[str, Any]]) -> None:
        """Puts back issues that could not be sent, they go out with the next report."""
        for item in issues:
            key = (item["guild_id"], item["type"], item["name"], item["route"], item["code"])
            existing = self._issues.get(key)

            if existing is not None:
                existing["count"] += item["count"]
            elif len(self._issues) < MAX_ISSUES:
                self._issues[key] = dict(item)
