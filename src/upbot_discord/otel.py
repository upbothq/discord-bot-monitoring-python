"""
OpenTelemetry tracing sent to Upbot. Needs the `otel` extra:

    pip install "upbot-discord-bot-monitoring[otel]" opentelemetry-instrumentation-aiohttp-client

Then call `start_tracing()` before the bot imports its database and HTTP libraries, or import
`upbot_discord.register` on the first line of the entry file.
"""

from __future__ import annotations

import gzip
import json
import os
import threading
import urllib.request
from collections import OrderedDict
from collections.abc import Sequence
from typing import Any, Optional

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import Decision, Sampler, SamplingResult
from opentelemetry.trace import StatusCode

from ._version import __version__
from .logger import logger
from .sampling import remote_sampling

DEFAULT_TRACES_ENDPOINT = "https://dash.upbot.app/api/otlp/v1/traces"

#: Instrumentations skipped unless listed in `instrumentations`: they add a span to every file
#: access or log line, which drowns the database and HTTP calls.
DISABLED_INSTRUMENTATIONS: frozenset[str] = frozenset({"logging", "threading", "asyncio"})

#: Traces held back at most, waiting to know whether they fail; the oldest are dropped first.
MAX_HELD_TRACES = 2_000

#: Spans held back at most, whatever their traces: keeps the memory of a busy bot bounded.
MAX_HELD_SPANS = 10_000

#: Traces remembered as dropped, so their late spans are left out too.
MAX_DROPPED_TRACES = 20_000

EXPORT_TIMEOUT = 10.0

_provider: Optional[TracerProvider] = None


def _in_ratio(trace_id: int, rate: float) -> bool:
    bound = int(min(max(rate, 0.0), 1.0) * 0xFFFFFFFF)

    return (trace_id & 0xFFFFFFFF) <= bound


class HeldTraces:
    """
    Traces outside the sample rate that are still recorded because failed traces are kept: their
    spans wait here and are only exported once one of them fails.

    The sampler holds a trace on the event loop, the batch processor releases spans from its own
    thread: every access goes through a lock.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Traces waiting to know whether they fail, with the spans that ended so far
        self._held: OrderedDict[int, list[ReadableSpan]] = OrderedDict()
        # Traces dropped for good: their root ended without an error, or they were evicted. Kept
        # apart, so the many unsampled traces that end fine never push out the ones still waiting
        self._dropped: OrderedDict[int, None] = OrderedDict()
        self._held_spans = 0

    @property
    def size(self) -> int:
        return self._held_spans

    def hold(self, trace_id: int) -> None:
        with self._lock:
            if len(self._held) >= MAX_HELD_TRACES:
                self._drop(next(iter(self._held)))

            self._held[trace_id] = []

    def _drop(self, trace_id: int) -> None:
        """Stops holding a trace: its spans so far and its later ones are not exported."""
        held = self._held.pop(trace_id, None)
        self._held_spans -= len(held or [])

        if len(self._dropped) >= MAX_DROPPED_TRACES:
            self._dropped.popitem(last=False)

        self._dropped[trace_id] = None

    def release(self, spans: Sequence[ReadableSpan]) -> list[ReadableSpan]:
        """Returns the spans to export now, keeping back the ones of traces that did not fail yet."""
        ready: list[ReadableSpan] = []

        with self._lock:
            for span in spans:
                trace_id = span.context.trace_id if span.context else 0

                if trace_id in self._dropped:
                    continue

                held = self._held.get(trace_id)

                if held is None:
                    ready.append(span)
                elif span.status.status_code is StatusCode.ERROR:
                    # The trace failed: send what was held, the spans after it are not held anymore
                    self._held_spans -= len(held)
                    del self._held[trace_id]
                    ready.extend(held)
                    ready.append(span)
                elif span.parent is None:
                    self._drop(trace_id)
                else:
                    held.append(span)
                    self._held_spans += 1

                    # Oldest traces first, until the spans fit again
                    while self._held_spans > MAX_HELD_SPANS and self._held:
                        self._drop(next(iter(self._held)))

        return ready


class UpbotSampler(Sampler):
    """
    Keeps a share of the traces, decided once per trace from its id; spans follow their parent, so a
    kept interaction keeps all its database and HTTP spans. The rate is the lowest of the local one
    and the one the dashboard sends, read for every new trace so it changes without a restart.
    """

    def __init__(self, local_rate: float, held: HeldTraces) -> None:
        self._local_rate = local_rate
        self._held = held

    def should_sample(
        self,
        parent_context: Optional[otel_context.Context],
        trace_id: int,
        name: str,
        kind: Any = None,
        attributes: Any = None,
        links: Any = None,
        trace_state: Any = None,
    ) -> SamplingResult:
        parent = trace.get_current_span(parent_context).get_span_context()

        if parent is not None and parent.is_valid:
            sampled = parent.trace_flags.sampled

            return SamplingResult(
                Decision.RECORD_AND_SAMPLE if sampled else Decision.DROP, attributes, parent.trace_state
            )

        remote = remote_sampling()

        if _in_ratio(trace_id, min(self._local_rate, remote.rate if remote else 1.0)):
            return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes)

        if remote is None or not remote.errors_only:
            return SamplingResult(Decision.DROP)

        # Whether it fails is only known once its spans end
        self._held.hold(trace_id)

        return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes)

    def get_description(self) -> str:
        return f"UpbotSampler{{{self._local_rate}}}"


def _value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}

    if isinstance(value, int):
        return {"intValue": str(value)}

    if isinstance(value, float):
        return {"doubleValue": value}

    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [_value(item) for item in value]}}

    return {"stringValue": str(value)}


def _attributes(attributes: Any) -> list[dict[str, Any]]:
    return [{"key": key, "value": _value(value)} for key, value in (attributes or {}).items()]


def encode_spans(spans: Sequence[ReadableSpan]) -> dict[str, Any]:
    """OTLP/HTTP JSON body: the Python SDK only ships a protobuf exporter, Upbot reads JSON."""
    resources: dict[int, tuple[Any, dict[tuple[str, str], list[dict[str, Any]]]]] = {}

    for span in spans:
        resource = span.resource
        scopes = resources.setdefault(id(resource), (resource, {}))[1]
        scope = span.instrumentation_scope
        key = (getattr(scope, "name", "") or "", getattr(scope, "version", "") or "")
        context = span.context
        parent = span.parent
        encoded: dict[str, Any] = {
            "traceId": format(context.trace_id, "032x") if context else "",
            "spanId": format(context.span_id, "016x") if context else "",
            "name": span.name,
            # OTLP counts span kinds from 1, the Python enum from 0
            "kind": span.kind.value + 1,
            "startTimeUnixNano": str(span.start_time or 0),
            "endTimeUnixNano": str(span.end_time or 0),
            "attributes": _attributes(span.attributes),
            "events": [
                {
                    "timeUnixNano": str(event.timestamp),
                    "name": event.name,
                    "attributes": _attributes(event.attributes),
                }
                for event in span.events
            ],
            "status": {"code": span.status.status_code.value, "message": span.status.description or ""},
        }

        if parent is not None and parent.span_id:
            encoded["parentSpanId"] = format(parent.span_id, "016x")

        scopes.setdefault(key, []).append(encoded)

    return {
        "resourceSpans": [
            {
                "resource": {"attributes": _attributes(resource.attributes if resource else {})},
                "scopeSpans": [
                    {"scope": {"name": name, "version": version}, "spans": encoded}
                    for (name, version), encoded in scopes.items()
                ],
            }
            for resource, scopes in resources.values()
        ]
    }


class UpbotSpanExporter(SpanExporter):
    """Sends the spans to Upbot as OTLP/HTTP JSON, leaving out the held traces until they fail."""

    def __init__(self, endpoint: str, token: str, held: Optional[HeldTraces] = None) -> None:
        self._endpoint = endpoint
        self._token = token
        self._held = held

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        ready = self._held.release(spans) if self._held is not None else list(spans)

        if not ready:
            return SpanExportResult.SUCCESS

        body = gzip.compress(json.dumps(encode_spans(ready), separators=(",", ":")).encode())
        request = urllib.request.Request(
            self._endpoint,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
                "User-Agent": f"upbot-discord-bot-monitoring/{__version__}",
            },
        )
        # The export itself must not be traced by the urllib instrumentation
        token = otel_context.attach(otel_context.set_value(otel_context._SUPPRESS_INSTRUMENTATION_KEY, True))

        try:
            with urllib.request.urlopen(request, timeout=EXPORT_TIMEOUT) as response:
                response.read()
        except Exception as error:
            logger.debug("Trace export failed: %r", error)
            return SpanExportResult.FAILURE
        finally:
            otel_context.detach(token)

        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


def instrument_libraries(enabled: Optional[set[str]] = None) -> list[str]:
    """
    Instruments every library that has an OpenTelemetry instrumentation package installed
    (opentelemetry-instrumentation-aiohttp-client, -asyncpg, -sqlalchemy, -redis…), like the
    `opentelemetry-instrument` command does, minus DISABLED_INSTRUMENTATIONS.
    """
    from importlib.metadata import entry_points

    try:
        from opentelemetry.instrumentation.dependencies import get_dependency_conflicts
    except ImportError:  # pragma: no cover
        logger.warning("opentelemetry-instrumentation is not installed, libraries are not instrumented")
        return []

    excluded = {
        name.strip() for name in os.environ.get("OTEL_PYTHON_DISABLED_INSTRUMENTATIONS", "").split(",")
    }
    group = "opentelemetry_instrumentor"
    found = entry_points(group=group) if hasattr(entry_points(), "select") else entry_points().get(group, [])
    instrumented = []

    for entry_point in found:
        name = entry_point.name

        if name in excluded or (name in DISABLED_INSTRUMENTATIONS and name not in (enabled or set())):
            continue

        try:
            instrumentor = entry_point.load()()

            # Instrumentations of libraries that are not installed are skipped quietly
            if get_dependency_conflicts(instrumentor.instrumentation_dependencies()):
                continue

            instrumentor.instrument(skip_dep_check=True)
            instrumented.append(name)
        except Exception as error:
            logger.debug("Instrumentation %s skipped: %r", name, error)

    logger.debug("Instrumented %s", ", ".join(instrumented) or "nothing")

    return instrumented


def _read_rate(value: Optional[str]) -> Optional[float]:
    try:
        return float(value) if value else None
    except ValueError:
        return None


def start_tracing(
    *,
    token: Optional[str] = None,
    endpoint: Optional[str] = None,
    service_name: Optional[str] = None,
    sample_rate: Optional[float] = None,
    instrumentations: bool = True,
    enabled_instrumentations: Optional[set[str]] = None,
) -> Optional[TracerProvider]:
    """
    Starts OpenTelemetry once per process, sending traces to Upbot. Call it before the bot imports
    its other modules, so the database and HTTP libraries get instrumented. Returns the tracer
    provider, to `provider.shutdown()` before exiting if the last spans matter.

    :param token: monitor token, defaults to UPBOT_TOKEN.
    :param endpoint: OTLP/HTTP traces endpoint, defaults to UPBOT_TRACES_ENDPOINT, then Upbot.
    :param service_name: name of the bot in the traces, defaults to OTEL_SERVICE_NAME, then "discord-bot".
    :param sample_rate: share of the traces to keep, from 0 to 1, defaults to UPBOT_TRACES_SAMPLE_RATE,
        then 1. The dashboard can lower it, not raise it.
    :param instrumentations: instrument the installed libraries, as `opentelemetry-instrument` does.
    :param enabled_instrumentations: names in DISABLED_INSTRUMENTATIONS to instrument anyway.
    """
    global _provider

    if _provider is not None:
        return _provider

    token = token or os.environ.get("UPBOT_TOKEN")

    if not token:
        logger.error("start_tracing: no token, pass `token` or set UPBOT_TOKEN, tracing is disabled")
        return None

    held = HeldTraces()
    rate = sample_rate if sample_rate is not None else _read_rate(os.environ.get("UPBOT_TRACES_SAMPLE_RATE"))
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": service_name or os.environ.get("OTEL_SERVICE_NAME") or "discord-bot"}
        ),
        sampler=UpbotSampler(1.0 if rate is None else rate, held),
    )
    provider.add_span_processor(
        BatchSpanProcessor(
            UpbotSpanExporter(
                endpoint or os.environ.get("UPBOT_TRACES_ENDPOINT") or DEFAULT_TRACES_ENDPOINT, token, held
            )
        )
    )
    trace.set_tracer_provider(provider)
    _provider = provider

    if instrumentations:
        instrument_libraries(enabled_instrumentations)

    return provider
