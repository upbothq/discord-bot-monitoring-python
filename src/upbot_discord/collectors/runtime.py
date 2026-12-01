from __future__ import annotations

import inspect
import os
import sys
import time
from typing import Any, Optional

#: Walking every guild is not free on big bots: caches are measured about once a minute.
INTERVAL = 60.0

#: discord.js names of the events, which the dashboard reads to recommend a lighter setup.
DISCORD_JS_EVENTS = {
    "message": "messageCreate",
    "message_edit": "messageUpdate",
    "raw_message_edit": "messageUpdate",
    "message_delete": "messageDelete",
    "raw_message_delete": "messageDelete",
    "bulk_message_delete": "messageDeleteBulk",
    "raw_bulk_message_delete": "messageDeleteBulk",
    "member_join": "guildMemberAdd",
    "member_remove": "guildMemberRemove",
    "raw_member_remove": "guildMemberRemove",
    "member_update": "guildMemberUpdate",
    "presence_update": "presenceUpdate",
    "typing": "typingStart",
    "raw_typing": "typingStart",
    "reaction_add": "messageReactionAdd",
    "raw_reaction_add": "messageReactionAdd",
    "reaction_remove": "messageReactionRemove",
    "raw_reaction_remove": "messageReactionRemove",
    "guild_join": "guildCreate",
    "guild_remove": "guildDelete",
    "interaction": "interactionCreate",
    "voice_state_update": "voiceStateUpdate",
}


def rss_bytes() -> int:
    """Resident memory of the process: current on Linux, the peak elsewhere."""
    try:
        with open("/proc/self/statm") as statm:
            return int(statm.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError, AttributeError):
        pass

    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Kilobytes on Linux, bytes on macOS
        return int(peak) if sys.platform == "darwin" else int(peak) * 1024
    except Exception:
        return 0


def megabytes(size: int) -> float:
    return round(size / 1024 / 1024, 1)


def listened_events(client: Any) -> list[str]:
    """Events the bot listens to, with @client.event or listeners of a commands.Bot."""
    names: set[str] = set()
    defaults = {"on_error"}

    for name in dir(client):
        if name.startswith("on_") and name not in defaults:
            try:
                value = getattr(client, name)
            except Exception:
                continue

            if inspect.iscoroutinefunction(value):
                names.add(name[3:])

    extra = getattr(client, "extra_events", None)

    if isinstance(extra, dict):
        names.update(name[3:] for name, listeners in extra.items() if name.startswith("on_") and listeners)

    return sorted({DISCORD_JS_EVENTS.get(name, name)[:100] for name in names})[:150]


class RuntimeCollector:
    """Sizes of the discord.py caches and of the process memory, with the intents and events."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._last_at = 0.0

    def snapshot(self, now: Optional[float] = None) -> Optional[dict[str, Any]]:
        now = time.monotonic() if now is None else now

        if self._last_at and now - self._last_at < INTERVAL:
            return None

        self._last_at = now
        client = self._client
        caches = {
            "guilds": 0,
            "channels": len(getattr(client, "private_channels", []) or []),
            "users": len(getattr(client, "users", []) or []),
            "members": 0,
            "presences": 0,
            "voice_states": 0,
            "roles": 0,
            "emojis": len(getattr(client, "emojis", []) or []),
            "messages": len(getattr(client, "cached_messages", []) or []),
        }
        intents = getattr(client, "intents", None)
        presences = bool(getattr(intents, "presences", False))

        for guild in getattr(client, "guilds", []) or []:
            caches["guilds"] += 1
            caches["channels"] += len(getattr(guild, "channels", []) or [])
            caches["roles"] += len(getattr(guild, "roles", []) or [])
            members = getattr(guild, "members", []) or []
            caches["members"] += len(members)

            if presences:
                # discord.py keeps presences on the members, the ones not offline hold one
                caches["presences"] += sum(
                    1 for member in members if str(getattr(member, "raw_status", "offline")) != "offline"
                )

            for channel in list(getattr(guild, "voice_channels", []) or []) + list(
                getattr(guild, "stage_channels", []) or []
            ):
                caches["voice_states"] += len(getattr(channel, "voice_states", {}) or {})

        rss = megabytes(rss_bytes())
        value = getattr(intents, "value", None)

        return {
            "caches": caches,
            # Python has no separate heap: the dashboard follows its growth through these figures
            "heap_used_mb": rss,
            "heap_total_mb": rss,
            "rss_mb": rss,
            "external_mb": 0,
            "intents": str(value) if isinstance(value, int) else None,
            "sweepers": [],
            "listened_events": listened_events(client),
        }

    def retry(self) -> None:
        """Stats that could not be sent are measured again with the next report."""
        self._last_at = 0.0
