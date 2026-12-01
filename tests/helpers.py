from __future__ import annotations

import json
from typing import Any, Optional

from multidict import CIMultiDict


class FakeResponse:
    """The parts of an aiohttp response the SDK reads."""

    def __init__(
        self, status: int, body: Optional[Any] = None, headers: Optional[dict[str, str]] = None
    ) -> None:
        self.status = status
        self.headers = CIMultiDict(headers or {})
        self._body = body

    async def json(self, content_type: Optional[str] = None) -> Any:
        if self._body is None:
            raise json.JSONDecodeError("empty", "", 0)

        return self._body


def command_payload(
    interaction_id: str = "1100000000000000001",
    name: str = "ticket",
    subcommand: Optional[str] = None,
    guild_id: Optional[str] = "1200000000000000001",
    token: str = "aW50ZXJhY3Rpb24tdG9rZW4",
) -> dict[str, Any]:
    data: dict[str, Any] = {"id": "1300000000000000001", "name": name, "type": 1}

    if subcommand:
        data["options"] = [{"name": subcommand, "type": 1, "options": []}]

    payload: dict[str, Any] = {
        "id": interaction_id,
        "application_id": "1400000000000000001",
        "type": 2,
        "token": token,
        "version": 1,
        "data": data,
        "app_permissions": "2048",
        "attachment_size_limit": 26214400,
        "locale": "en-US",
        "channel_id": "1500000000000000001",
        "user": {"id": "1600000000000000001", "username": "someone", "discriminator": "0", "avatar": None},
    }

    if guild_id:
        payload["guild_id"] = guild_id

    return payload
