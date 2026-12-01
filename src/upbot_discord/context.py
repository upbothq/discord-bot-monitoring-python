from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class DiscordContext:
    """What the bot is handling when it calls the Discord API: a command, a component or an event."""

    guild_id: Optional[str]
    #: Interaction kind (chat_input, button…) or "event".
    type: str
    #: Command path, normalized custom ID or event name.
    name: str
    #: Permissions of the bot in the channel, as a decimal bitfield, when Discord sent them.
    app_permissions: Optional[str] = None


#: Set while discord.py parses a gateway event: the tasks it creates for the listeners, commands
#: and views copy it, so a failed REST request is attributed to the guild and the command.
current_context: ContextVar[Optional[DiscordContext]] = ContextVar("upbot_discord_context", default=None)


def snowflake(value: Any) -> Optional[str]:
    if isinstance(value, int) and value > 0:
        return str(value)

    return value if isinstance(value, str) and value.isdigit() else None
