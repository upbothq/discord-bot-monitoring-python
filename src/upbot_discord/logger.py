from __future__ import annotations

import logging

logger = logging.getLogger("upbot_discord")


def enable_debug() -> None:
    """Logs what the SDK does, on stderr unless the bot already configured a handler for it."""
    logger.setLevel(logging.DEBUG)

    if not logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("[upbot_discord] %(levelname)s %(message)s"))
        logger.addHandler(handler)
