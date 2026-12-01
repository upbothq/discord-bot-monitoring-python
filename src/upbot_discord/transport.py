from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Optional

import aiohttp

from ._version import __version__
from .tracing import Tracing

#: A slow API must never pile up pending requests or hold the process on shutdown.
REQUEST_TIMEOUT = 5.0


@dataclass
class SendResult:
    ok: bool
    config: Optional[dict[str, Any]] = None
    #: The token is refused, retrying cannot succeed.
    fatal: bool = False
    #: The report was rejected as is, its metrics must not be sent again.
    discard: bool = False
    retry_after: Optional[float] = None
    status: Optional[int] = None
    reason: str = ""


class Transport:
    def __init__(
        self, endpoint: str, token: str, tracing: Optional[Tracing] = None, timeout: float = REQUEST_TIMEOUT
    ):
        self._endpoint = endpoint
        self._token = token
        self._tracing = tracing
        self._timeout = timeout
        self._session: Optional[aiohttp.ClientSession] = None

    async def send(self, report: dict[str, Any]) -> SendResult:
        try:
            body = json.dumps(report, separators=(",", ":"))

            if self._tracing is not None:
                with self._tracing.untraced():
                    status, retry_after, text = await self._post(body)
            else:
                status, retry_after, text = await self._post(body)
        except Exception as error:
            return SendResult(ok=False, reason=str(error) or type(error).__name__)

        if 200 <= status < 300:
            return SendResult(ok=True, config=_parse_config(text), status=status)

        try:
            retry = float(retry_after) if retry_after else None
        except ValueError:
            retry = None

        return SendResult(
            ok=False,
            fatal=status in (401, 403),
            # 404 and 5xx can come from a deploy in progress, retry them; other 4xx will fail again
            discard=400 <= status < 500 and status not in (404, 429),
            retry_after=retry if retry and retry > 0 else None,
            status=status,
            reason=f"HTTP {status} {text[:300]}",
        )

    async def _post(self, body: str) -> tuple[int, Optional[str], str]:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout))

        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-upbot-package-version": __version__,
        }

        async with self._session.post(self._endpoint, data=body, headers=headers) as response:
            return response.status, response.headers.get("Retry-After"), await response.text()

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()


def _parse_config(text: str) -> Optional[dict[str, Any]]:
    if not text:
        return None

    try:
        parsed = json.loads(text)
    except ValueError:
        return None

    return parsed if isinstance(parsed, dict) else None
