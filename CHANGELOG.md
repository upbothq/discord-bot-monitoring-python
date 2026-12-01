# Changelog

## 0.2.1

- A monitor created in `setup_hook` or after the login measures interactions and rate limits too: it joins the HTTP session discord.py already opened.
- A listener, command, view or modal that raises marks its span as failed, from the exception discord.py logs.
- Failed traces kept below the sample rate: the held traces are safe across the event loop and the export thread, and traces that end fine no longer push out the ones still waiting.
- Presences are sampled past 20,000 cached members, so measuring the caches no longer blocks the event loop on big bots.
- The release fingerprint reads the directory of the bot's script instead of the working directory.
- Tracking interactions no longer copies the list of recent ones for each new interaction.

## 0.2.0

- Rate limits also count the waits discord.py makes on its own when a bucket is exhausted, not only 429 responses, like the discord.js SDK.
- Each Discord event the bot listens to gets a span lasting until its listeners finish, with the database and HTTP calls they make.

## 0.1.0

First release, on par with the discord.js SDK 0.4: shards, interactions, rate limits and invalid requests, errors per server, releases, runtime stats and OpenTelemetry traces with sampling from the dashboard.
