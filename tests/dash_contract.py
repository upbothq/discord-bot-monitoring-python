"""
The validation rules of POST /api/telemetry in the dashboard (StoreTelemetryRequest), checked on
every report the tests send. Keep in sync until the dashboard publishes a JSON Schema.
"""

from __future__ import annotations

import re
from typing import Any

INTERACTION_TYPES = {
    "chat_input",
    "user_context",
    "message_context",
    "primary_entry_point",
    "autocomplete",
    "button",
    "select_menu",
    "modal",
}
BUCKET_COUNT = 10


def _int(value: Any, minimum: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _string(value: Any, max_length: int) -> bool:
    return isinstance(value, str) and len(value) <= max_length


def validate_report(report: dict[str, Any]) -> list[str]:
    errors: list[str] = []

    def check(condition: bool, field: str) -> None:
        if not condition:
            errors.append(field)

    check(_string(report.get("instance_id"), 64), "instance_id")
    check(report.get("sdk_version") is None or _string(report["sdk_version"], 50), "sdk_version")
    check(report.get("runtime") is None or _string(report["runtime"], 50), "runtime")
    check(_int(report.get("shard_count"), 1), "shard_count")
    check(_number(report.get("memory_usage")), "memory_usage")
    check(_int(report.get("uptime")), "uptime")

    shards = report.get("shards")
    check(isinstance(shards, list) and 1 <= len(shards) <= 1000, "shards")

    for shard in shards or []:
        check(_int(shard.get("shard_id")), "shards.*.shard_id")
        check(shard.get("status") in {"online", "offline", "reconnecting", "error"}, "shards.*.status")
        check(_int(shard.get("guild_count")), "shards.*.guild_count")
        check(_int(shard.get("member_count")), "shards.*.member_count")
        check(_int(shard.get("ping"), -1), "shards.*.ping")

    check(isinstance(report.get("interactions"), list), "interactions")

    for item in report.get("interactions") or []:
        check(item.get("type") in INTERACTION_TYPES, "interactions.*.type")
        check(_string(item.get("name"), 100), "interactions.*.name")
        for key in ("calls", "errors", "unanswered"):
            check(_int(item.get(key)), f"interactions.*.{key}")
        check(_number(item.get("latency_sum_ms")), "interactions.*.latency_sum_ms")
        buckets = item.get("latency_buckets")
        check(
            isinstance(buckets, list) and len(buckets) == BUCKET_COUNT and all(map(_int, buckets)),
            "latency_buckets",
        )
        codes = item.get("error_codes")
        check(isinstance(codes, dict) and len(codes) <= 30 and all(map(_int, codes.values())), "error_codes")

    check(isinstance(report.get("rate_limits"), list), "rate_limits")

    for item in report.get("rate_limits") or []:
        check(_string(item.get("route"), 200), "rate_limits.*.route")
        check(_string(item.get("method"), 10), "rate_limits.*.method")
        check(_string(item.get("scope"), 10), "rate_limits.*.scope")
        check(isinstance(item.get("global"), bool), "rate_limits.*.global")
        check(_int(item.get("hits")), "rate_limits.*.hits")
        check(_int(item.get("max_retry_after_ms")), "rate_limits.*.max_retry_after_ms")

    check(_int(report.get("invalid_requests")), "invalid_requests")

    for issue in report.get("guild_issues", []):
        check(
            isinstance(issue.get("guild_id"), str)
            and re.fullmatch(r"\d{1,25}", issue["guild_id"]) is not None,
            "guild_id",
        )
        check(_string(issue.get("type"), 30), "guild_issues.*.type")
        check(_string(issue.get("name"), 100), "guild_issues.*.name")
        check(_string(issue.get("route"), 200), "guild_issues.*.route")
        check(_string(issue.get("code"), 20), "guild_issues.*.code")
        check(_int(issue.get("count"), 1), "guild_issues.*.count")
        permissions = issue.get("app_permissions")
        check(permissions is None or re.fullmatch(r"\d{1,30}", permissions) is not None, "app_permissions")

    release = report.get("release")

    if release is not None:
        check(_string(release.get("id"), 100), "release.id")
        check(release.get("source") in {"env", "git", "files"}, "release.source")

    stats = report.get("runtime_stats")

    if stats is not None:
        caches = stats.get("caches")
        check(isinstance(caches, dict) and len(caches) <= 20 and all(map(_int, caches.values())), "caches")
        for key in ("heap_used_mb", "heap_total_mb", "rss_mb", "external_mb"):
            check(_number(stats.get(key)), f"runtime_stats.{key}")
        intents = stats.get("intents")
        check(intents is None or re.fullmatch(r"\d{1,30}", intents) is not None, "runtime_stats.intents")
        check(isinstance(stats.get("sweepers"), list) and len(stats["sweepers"]) <= 20, "sweepers")
        events = stats.get("listened_events")
        check(
            isinstance(events, list) and len(events) <= 150 and all(_string(e, 100) for e in events), "events"
        )

    return errors
