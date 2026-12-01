from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class TraceSampling:
    """Trace sampling the dashboard sends back with each report."""

    #: Share of the traces to keep, from 0 to 1.
    rate: float
    #: Keep every failed trace, whatever the rate.
    errors_only: bool


_remote: Optional[TraceSampling] = None


def remote_sampling() -> Optional[TraceSampling]:
    return _remote


def set_remote_sampling(sampling: Optional[TraceSampling]) -> None:
    global _remote
    _remote = sampling
