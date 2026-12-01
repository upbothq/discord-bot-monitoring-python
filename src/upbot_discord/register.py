"""
Starts tracing on import, configured from the environment (UPBOT_TOKEN, UPBOT_TRACES_SAMPLE_RATE,
OTEL_SERVICE_NAME). Import it on the first line of the bot's entry file:

    import upbot_discord.register  # noqa: F401

    # isort: split
    import discord
"""

from .otel import start_tracing

start_tracing()
