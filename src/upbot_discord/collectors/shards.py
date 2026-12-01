from __future__ import annotations

import math
from typing import Any, Optional


def owned_shard_ids(client: Any) -> list[int]:
    """Shards this process runs: every shard of an AutoShardedClient, or the single one of a Client."""
    shards = getattr(client, "shards", None)

    if isinstance(shards, dict) and shards:
        return sorted(shards)

    shard_ids = getattr(client, "shard_ids", None)

    if shard_ids:
        return sorted(shard_ids)

    return [getattr(client, "shard_id", None) or 0]


def total_shard_count(client: Any) -> int:
    count = getattr(client, "shard_count", None)

    return count if isinstance(count, int) and count > 0 else 1


def _ping(latency: Any) -> int:
    try:
        value = float(latency)
    except (TypeError, ValueError):
        return -1

    return round(value * 1000) if math.isfinite(value) and value >= 0 else -1


class ShardCollector:
    """
    Status, ping, guilds and members of every shard of this process, read from the public state of
    the client: the websocket of each shard is open or not, there is no event to follow.
    """

    def __init__(self, client: Any) -> None:
        self._client = client

    def statuses(self) -> dict[int, str]:
        return {shard_id: self._status(shard_id) for shard_id in owned_shard_ids(self._client)}

    def snapshot(self, forced_status: Optional[str] = None) -> list[dict[str, Any]]:
        ids = owned_shard_ids(self._client)
        counts = {shard_id: [0, 0] for shard_id in ids}

        # One pass over the cache, a process can own many shards and many guilds
        for guild in getattr(self._client, "guilds", []):
            count = counts.get(getattr(guild, "shard_id", 0) or 0)

            if count is not None:
                count[0] += 1
                count[1] += getattr(guild, "member_count", None) or 0

        return [
            {
                "shard_id": shard_id,
                "status": forced_status or self._status(shard_id),
                "guild_count": counts[shard_id][0],
                "member_count": counts[shard_id][1],
                "ping": self._ping(shard_id),
            }
            for shard_id in ids
        ]

    def _status(self, shard_id: int) -> str:
        client = self._client

        try:
            if client.is_closed():
                return "offline"

            shards = getattr(client, "shards", None)

            if isinstance(shards, dict):
                info = shards.get(shard_id)

                if info is None:
                    return "offline"

                return "reconnecting" if info.is_closed() else "online"

            ws = getattr(client, "ws", None)

            if ws is None or not getattr(ws, "open", False):
                # discord.py reconnects on its own until the client is closed
                return "reconnecting"

            return "online" if client.is_ready() else "reconnecting"
        except Exception:
            return "error"

    def _ping(self, shard_id: int) -> int:
        shards = getattr(self._client, "shards", None)

        try:
            if isinstance(shards, dict):
                info = shards.get(shard_id)

                return _ping(info.latency) if info is not None else -1

            return _ping(self._client.latency)
        except Exception:
            return -1
