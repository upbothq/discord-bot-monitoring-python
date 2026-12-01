from __future__ import annotations

import re
from typing import Any, Optional

DISCORD_HOSTS = frozenset({"discord.com", "discordapp.com", "canary.discord.com", "ptb.discord.com"})

_API_PATH = re.compile(r"^/api(?:/v\d+)?(/.*)$")
_SNOWFLAKE = re.compile(r"^\d{15,25}$")
_CALLBACK = re.compile(r"^/interactions/(\d+)/([^/]+)/callback$")
_WEBHOOK = re.compile(r"^/webhooks/(\d+)/([^/]+)(?:/.*)?$")


def api_path(url: Any) -> Optional[str]:
    """Path of a Discord REST API call without the /api/v10 prefix, None for any other request."""
    host = getattr(url, "host", None)
    path = getattr(url, "path", None)

    if host not in DISCORD_HOSTS or not isinstance(path, str):
        return None

    match = _API_PATH.match(path)

    return match.group(1) if match else None


def normalize_route(path: str) -> str:
    """Route of a request, as discord.js names it: /channels/:id/messages, /webhooks/:id/:token."""
    parts = path.split("/")
    route: list[str] = []

    for index, part in enumerate(parts):
        if (
            index >= 2
            and parts[index - 2] in ("interactions", "webhooks")
            and _SNOWFLAKE.match(parts[index - 1])
        ):
            route.append(":token")
        elif _SNOWFLAKE.match(part):
            route.append(":id")
        elif index >= 1 and parts[index - 1] == "reactions":
            route.append(":reaction")
        else:
            route.append(part)

    return "/".join(route)


def interaction_callback(path: str) -> Optional[str]:
    """Interaction id of an initial response, POST /interactions/:id/:token/callback."""
    match = _CALLBACK.match(path)

    return match.group(1) if match else None


def webhook_token(path: str) -> Optional[str]:
    """Token of a webhook call, which is the interaction token for follow-ups and edits."""
    match = _WEBHOOK.match(path)

    return match.group(2) if match else None
