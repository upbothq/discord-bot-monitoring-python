"""Upbot monitoring for discord.py bots: uptime, shards, commands, traces, rate limits and memory."""

from ._version import __version__
from .collectors.histogram import LATENCY_BUCKETS_MS
from .collectors.interactions import default_normalize_custom_id
from .monitor import BotMonitor

__all__ = ["LATENCY_BUCKETS_MS", "BotMonitor", "__version__", "default_normalize_custom_id"]
