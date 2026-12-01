from __future__ import annotations

import asyncio
import contextlib
import contextvars
import math
import os
import platform
import re
import signal
import time
import uuid
from typing import Any, Callable, Optional

from ._version import __version__
from .collectors.guild_issues import GuildIssueCollector
from .collectors.interactions import InteractionCollector
from .collectors.rate_limits import RateLimitCollector
from .collectors.runtime import RuntimeCollector, rss_bytes
from .collectors.shards import ShardCollector, total_shard_count
from .errors import SpanErrors
from .gateway import GatewayHooks
from .http import HttpObserver
from .logger import enable_debug, logger
from .release import detect_release
from .sampling import TraceSampling, set_remote_sampling
from .tracing import Tracing
from .transport import SendResult, Transport

DEFAULT_ENDPOINT = "https://dash.upbot.app/api/telemetry"
DEFAULT_INTERVAL = 10.0
MIN_INTERVAL = 5.0
MAX_INTERVAL = 120.0
MAX_BACKOFF = 300.0
#: A shard changing status is reported shortly after, without waiting for the next interval.
STATUS_CHANGE_DELAY = 1.0
#: The shards are read this often to notice a status change.
STATUS_POLL_INTERVAL = 1.0
#: The offline report sent on close must not hold the bot's shutdown.
SHUTDOWN_TIMEOUT = 5.0


def library_version() -> str:
    """The Discord library providing the `discord` module: discord.py, or a fork using its name."""
    from importlib.metadata import PackageNotFoundError, version

    # Python 3.9 does not normalize distribution names: discord.py is installed as discord_py
    for name, candidates in (
        ("discord.py", ("discord.py", "discord-py", "discord_py")),
        ("py-cord", ("py-cord", "py_cord")),
    ):
        for candidate in candidates:
            try:
                return f"{name} {version(candidate)}"
            except PackageNotFoundError:
                continue

    import discord

    return f"discord {getattr(discord, '__version__', 'unknown')}"


class BotMonitor:
    """
    Sends one report per process at a regular interval: the status of every shard it owns, plus
    interaction and REST metrics aggregated since the previous report. Works with `discord.Client`,
    `commands.Bot` and their auto-sharded versions.

    Create it before `client.start()` or `client.run()`: it follows the REST requests through the
    `http_trace` of the client, which is only read when the client logs in.
    """

    def __init__(
        self,
        client: Any,
        *,
        token: Optional[str] = None,
        endpoint: Optional[str] = None,
        interval: float = DEFAULT_INTERVAL,
        debug: bool = False,
        interactions: bool = True,
        rate_limits: bool = True,
        tracing: bool = True,
        events: bool = True,
        normalize_custom_id: Optional[Callable[[str], str]] = None,
    ) -> None:
        """
        :param client: the discord.py client or bot.
        :param token: monitor token from the Upbot dashboard, defaults to the UPBOT_TOKEN variable.
        :param endpoint: full URL of the telemetry endpoint.
        :param interval: report interval in seconds, the dashboard can override it.
        :param debug: log what the SDK does.
        :param interactions: measure interactions: calls, response time, errors and unanswered ones.
        :param rate_limits: count 429 responses and invalid requests on the REST API.
        :param tracing: open an OpenTelemetry span per interaction when OpenTelemetry is set up.
        :param events: attribute the Discord API errors of event listeners to their guild.
        :param normalize_custom_id: groups dynamic custom IDs of components under one name. By
            default IDs, snowflakes and UUIDs are replaced with `*`, e.g. `ticket:close:*`.
        """
        if debug:
            enable_debug()

        self.client = client
        self._interval = _clamp_interval(interval)
        self._instance_id = str(uuid.uuid4())
        self._library = library_version()
        self._tracing = Tracing()
        self._issues = GuildIssueCollector()
        self._shards = ShardCollector(client)
        self._runtime = RuntimeCollector(client)
        self._interactions = (
            InteractionCollector(self._tracing if tracing else None, normalize_custom_id)
            if interactions
            else None
        )
        self._rate_limits = RateLimitCollector() if rate_limits else None
        self._release: Optional[dict[str, str]] = None
        self._ready_at: Optional[float] = None
        self._task: Optional[asyncio.Task[None]] = None
        self._watcher: Optional[asyncio.Task[None]] = None
        self._wake: Optional[asyncio.Event] = None
        self._lock: Optional[asyncio.Lock] = None
        self._failures = 0
        self._shutting_down = False
        self._destroyed = False
        self._original_close: Any = None
        self._signal_loop: Optional[asyncio.AbstractEventLoop] = None
        # Fire-and-forget tasks, referenced until done so they are not garbage collected
        self._background: set[asyncio.Future[Any]] = set()

        if self._interactions is not None:
            self._interactions.issues = self._issues

        if self._rate_limits is not None:
            self._rate_limits.issues = self._issues

        if not self._library.startswith("discord.py"):
            logger.warning("BotMonitor supports discord.py, %s may not report everything", self._library)

        token = token or os.environ.get("UPBOT_TOKEN")

        if not token:
            logger.error("BotMonitor: no token, pass `token` or set UPBOT_TOKEN, monitoring is disabled")
            self._transport: Optional[Transport] = None
            self._gateway: Optional[GatewayHooks] = None
            return

        self._transport = Transport(_resolve_endpoint(endpoint), token, self._tracing)
        self._gateway = GatewayHooks(
            client, self._interactions, events, self._ensure_started, self._tracing if tracing else None
        )
        self._gateway.register()
        # Listeners and commands that raise mark their span failed, only when spans can be recorded
        self._span_errors: Optional[SpanErrors] = (
            SpanErrors() if tracing and self._tracing.available else None
        )

        if self._span_errors is not None:
            self._span_errors.register()

        HttpObserver(self._interactions, self._rate_limits, self._ensure_started).attach(client)
        self._patch_close()

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # Started by the first request or gateway event of the client, inside its event loop
            return

        self._ensure_started()

    async def shutdown(self) -> None:
        """Reports every shard as offline, then stops monitoring. Called when the client closes."""
        if self._shutting_down or self._destroyed or self._task is None:
            self.destroy()
            return

        self._shutting_down = True

        if self._wake is not None:
            self._wake.set()

        try:
            await asyncio.wait_for(self._send("offline"), SHUTDOWN_TIMEOUT)
        except Exception as error:
            logger.debug("The offline report failed: %r", error)

        self.destroy()

        if self._transport is not None:
            await self._transport.close()

    def destroy(self) -> None:
        """Stops monitoring and removes everything the library added to the client."""
        if self._destroyed:
            return

        self._destroyed = True

        if self._gateway is not None:
            self._gateway.unregister()

        if getattr(self, "_span_errors", None) is not None:
            self._span_errors.unregister()

        if self._interactions is not None:
            self._interactions.close()

        self._restore_close()
        self._remove_signal_handler()

        current = asyncio.current_task() if _has_running_loop() else None

        for task in (self._task, self._watcher):
            if task is not None and task is not current and not task.done():
                task.cancel()

        if self._transport is not None and _has_running_loop() and not self._shutting_down:
            self._spawn(self._transport.close())

    # Lifecycle

    def _ensure_started(self) -> None:
        if self._task is not None or self._destroyed or self._transport is None:
            return

        loop = asyncio.get_running_loop()
        # A fresh context: the reports must not run in the guild context or the span of the caller
        self._task = contextvars.Context().run(loop.create_task, self._run())

    async def _run(self) -> None:
        try:
            self._wake = asyncio.Event()
            self._lock = asyncio.Lock()

            while not self.client.is_ready():
                await asyncio.sleep(0.5)

            self._ready_at = time.monotonic()
            logger.info("Monitor started for %s", self.client.user)
            self._add_signal_handler()
            self._watcher = asyncio.ensure_future(self._watch_shards())
            # Tells a deployment from a restart, read off the event loop
            self._release = await asyncio.get_running_loop().run_in_executor(None, detect_release)

            delay: Optional[float] = 0.0

            while delay is not None and not self._stopping:
                await self._sleep(delay)

                if self._stopping:
                    break

                delay = await self._tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("BotMonitor stopped unexpectedly")

    @property
    def _stopping(self) -> bool:
        return self._destroyed or self._shutting_down

    async def _sleep(self, delay: float) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + delay
        wake = self._wake
        assert wake is not None

        while not self._stopping:
            remaining = deadline - loop.time()

            if remaining <= 0:
                return

            wake.clear()

            try:
                await asyncio.wait_for(wake.wait(), remaining)
            except asyncio.TimeoutError:
                return

            # A shard changed status: report it soon, unless the API is failing and the backoff decides
            if self._failures == 0:
                deadline = min(deadline, loop.time() + STATUS_CHANGE_DELAY)

    async def _watch_shards(self) -> None:
        previous = self._shards.statuses()

        while not self._stopping:
            await asyncio.sleep(STATUS_POLL_INTERVAL)
            current = self._shards.statuses()

            if current != previous:
                logger.debug("Shard status changed: %s", current)
                previous = current

                if self._wake is not None:
                    self._wake.set()

    async def _tick(self) -> Optional[float]:
        result = await self._send()

        if result is None or self._stopping:
            return None

        if result.ok:
            if self._failures > 0:
                logger.info("Reports are delivered again")

            self._failures = 0
            self._apply_config(result.config)

            return self._interval

        if result.fatal:
            logger.error("BotMonitor: the token was refused (HTTP %s), monitoring is disabled", result.status)
            self.destroy()

            return None

        self._failures += 1

        # Rate limits are expected while a bot restarts many shards at once
        if result.status == 429 or self._failures > 1:
            logger.debug("Report failed, retrying: %s", result.reason)
        else:
            logger.warning("BotMonitor: report failed, retrying with backoff: %s", result.reason)

        return result.retry_after or min(self._interval * 2**self._failures, MAX_BACKOFF)

    # Reports

    async def _send(self, forced_status: Optional[str] = None) -> Optional[SendResult]:
        if self._lock is None:
            return None

        async with self._lock:
            return await self._send_report(forced_status)

    async def _send_report(self, forced_status: Optional[str]) -> Optional[SendResult]:
        transport = self._transport

        if transport is None:
            return None

        interactions = self._interactions.snapshot() if self._interactions is not None else []
        rate_limits, invalid_requests = (
            self._rate_limits.snapshot() if self._rate_limits is not None else ([], 0)
        )
        issues = self._issues.snapshot()
        runtime_stats = None if forced_status else self._runtime.snapshot()
        shards = self._shards.snapshot(forced_status)

        report: dict[str, Any] = {
            "instance_id": self._instance_id,
            "sdk_version": __version__,
            "library": self._library,
            "runtime": f"python {platform.python_version()}",
            "shard_count": max(total_shard_count(self.client), len(shards)),
            "memory_usage": round(rss_bytes() / 1024 / 1024, 2),
            "uptime": round((time.monotonic() - self._ready_at) * 1000) if self._ready_at else 0,
            "shards": shards,
            "interactions": interactions,
            "rate_limits": rate_limits,
            "invalid_requests": invalid_requests,
            "guild_issues": issues,
        }

        if self._release is not None:
            report["release"] = self._release

        if runtime_stats is not None:
            report["runtime_stats"] = runtime_stats

        logger.debug("Reporting %d shard(s) and %d interaction name(s)", len(shards), len(interactions))

        result = await transport.send(report)

        if not result.ok and not result.discard:
            if self._interactions is not None:
                self._interactions.restore(interactions)

            if self._rate_limits is not None:
                self._rate_limits.restore(rate_limits, invalid_requests)

            self._issues.restore(issues)

            if runtime_stats is not None:
                self._runtime.retry()

        if not result.ok and result.discard and not result.fatal:
            logger.error("BotMonitor: report rejected: %s", result.reason)

        return result

    def _apply_config(self, config: Optional[dict[str, Any]]) -> None:
        if not config:
            return

        interval_ms = config.get("interval_ms")

        if isinstance(interval_ms, (int, float)) and not isinstance(interval_ms, bool):
            self._interval = _clamp_interval(interval_ms / 1000)

        if self._interactions is not None and isinstance(config.get("interactions"), bool):
            self._interactions.enabled = config["interactions"]

        if self._rate_limits is not None and isinstance(config.get("rate_limits"), bool):
            self._rate_limits.enabled = config["rate_limits"]

        # Read by the sampler of start_tracing() for every new trace
        traces = config.get("traces")

        if isinstance(traces, dict):
            rate = traces.get("sample_rate")

            if isinstance(rate, (int, float)) and not isinstance(rate, bool) and math.isfinite(rate):
                set_remote_sampling(
                    TraceSampling(
                        rate=min(max(float(rate), 0.0), 1.0), errors_only=traces.get("errors_only") is True
                    )
                )

    # Client integration

    def _patch_close(self) -> None:
        """Reports the shards offline when the bot closes the client, before it disconnects."""
        client = self.client
        original = client.close
        monitor = self

        async def close(*args: Any, **kwargs: Any) -> Any:
            try:
                await monitor.shutdown()
            except Exception:
                logger.exception("BotMonitor: failed to shutdown cleanly")

            return await original(*args, **kwargs)

        close.__upbot_original__ = original  # type: ignore[attr-defined]
        self._original_close = original
        client.close = close

    def _restore_close(self) -> None:
        original = self._original_close
        self._original_close = None

        if original is None:
            return

        current = self.client.__dict__.get("close")

        # Another library may have wrapped close after us, leave its wrapper in place then
        if getattr(current, "__upbot_original__", None) is not original:
            return

        if getattr(original, "__self__", None) is self.client:
            del self.client.__dict__["close"]
        else:
            self.client.close = original

    def _add_signal_handler(self) -> None:
        """
        On SIGTERM (docker stop, systemd), closes the client like Ctrl+C does, so the shards are
        reported offline. Only when the bot has no SIGTERM handler of its own.
        """
        if signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL:
            return

        loop = asyncio.get_running_loop()

        try:
            loop.add_signal_handler(signal.SIGTERM, self._on_sigterm)
        except (NotImplementedError, RuntimeError, ValueError):
            return

        self._signal_loop = loop

    def _remove_signal_handler(self) -> None:
        loop = self._signal_loop
        self._signal_loop = None

        if loop is not None and not loop.is_closed():
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.remove_signal_handler(signal.SIGTERM)

    def _on_sigterm(self) -> None:
        self._remove_signal_handler()
        self._spawn(self.client.close())

    def _spawn(self, coroutine: Any) -> None:
        future = asyncio.ensure_future(coroutine)
        self._background.add(future)
        future.add_done_callback(self._background.discard)


def _has_running_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False

    return True


def _clamp_interval(interval: float) -> float:
    if not isinstance(interval, (int, float)) or not math.isfinite(interval):
        return DEFAULT_INTERVAL

    return min(max(float(interval), MIN_INTERVAL), MAX_INTERVAL)


def _resolve_endpoint(endpoint: Optional[str]) -> str:
    if not endpoint:
        return DEFAULT_ENDPOINT

    return re.sub(r"/api/shards/?$", "/api/telemetry", endpoint)
