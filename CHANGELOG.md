# Changelog

## 0.2.0

- Rate limits also count the waits discord.py makes on its own when a bucket is exhausted, not only 429 responses, like the discord.js SDK.
- Each Discord event the bot listens to gets a span lasting until its listeners finish, with the database and HTTP calls they make.

## 0.1.0

First release, on par with the discord.js SDK 0.4: shards, interactions, rate limits and invalid requests, errors per server, releases, runtime stats and OpenTelemetry traces with sampling from the dashboard.
