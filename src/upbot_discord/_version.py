from __future__ import annotations

try:
    from importlib.metadata import PackageNotFoundError, version
except ImportError:  # pragma: no cover
    version = None  # type: ignore[assignment]

try:
    __version__: str = version("upbot-discord-bot-monitoring") if version else "0.0.0"
except PackageNotFoundError:  # pragma: no cover, running from a checkout
    __version__ = "0.0.0"
