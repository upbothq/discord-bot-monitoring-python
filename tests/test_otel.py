from __future__ import annotations

from collections.abc import Sequence

import pytest
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import SpanKind, Status, StatusCode

from upbot_discord.otel import HeldTraces, UpbotSampler, UpbotSpanExporter, encode_spans
from upbot_discord.sampling import TraceSampling, set_remote_sampling


class Memory(SpanExporter):
    def __init__(self) -> None:
        self.spans: list[ReadableSpan] = []

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS


class Holding(UpbotSpanExporter):
    """The exporter of the SDK, posting to memory instead of Upbot."""

    def __init__(self, held: HeldTraces, memory: Memory) -> None:
        super().__init__("http://unused", "token", held)
        self._memory = memory

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        assert self._held is not None
        return self._memory.export(self._held.release(spans))


@pytest.fixture(autouse=True)
def reset_sampling():
    yield
    set_remote_sampling(None)


def provider(rate: float, held: HeldTraces, memory: Memory) -> TracerProvider:
    tracer_provider = TracerProvider(sampler=UpbotSampler(rate, held))
    tracer_provider.add_span_processor(SimpleSpanProcessor(Holding(held, memory)))
    return tracer_provider


def test_full_rate_keeps_every_trace_with_its_children():
    held, memory = HeldTraces(), Memory()
    tracer = provider(1.0, held, memory).get_tracer("test")

    with tracer.start_as_current_span("interaction /ticket"), tracer.start_as_current_span("SELECT tickets"):
        pass

    assert [span.name for span in memory.spans] == ["SELECT tickets", "interaction /ticket"]


def test_zero_rate_drops_traces():
    held, memory = HeldTraces(), Memory()
    tracer = provider(0.0, held, memory).get_tracer("test")

    with tracer.start_as_current_span("interaction /ticket"):
        pass

    assert memory.spans == []


def test_failed_traces_are_kept_below_the_rate_when_the_dashboard_asks():
    set_remote_sampling(TraceSampling(rate=0.0, errors_only=True))
    held, memory = HeldTraces(), Memory()
    tracer = provider(1.0, held, memory).get_tracer("test")

    with tracer.start_as_current_span("interaction /ok"), tracer.start_as_current_span("SELECT 1"):
        pass

    assert memory.spans == []
    assert held.size == 0

    with tracer.start_as_current_span("interaction /fails") as root:
        with tracer.start_as_current_span("SELECT 1"):
            pass
        root.set_status(Status(StatusCode.ERROR, "boom"))

    assert [span.name for span in memory.spans] == ["SELECT 1", "interaction /fails"]


def test_dashboard_can_only_lower_the_local_rate():
    set_remote_sampling(TraceSampling(rate=1.0, errors_only=False))
    held, memory = HeldTraces(), Memory()
    tracer = provider(0.0, held, memory).get_tracer("test")

    with tracer.start_as_current_span("interaction /ticket"):
        pass

    assert memory.spans == []


def test_spans_are_encoded_as_otlp_json():
    memory = Memory()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(memory))
    tracer = tracer_provider.get_tracer("upbot-test", "1.0")

    with (
        tracer.start_as_current_span(
            "interaction /ticket", kind=SpanKind.SERVER, attributes={"discord.guild.id": "12"}
        ),
        tracer.start_as_current_span(
            "SELECT", attributes={"db.rows": 3, "db.cached": False, "ratio": 0.5}
        ) as child,
    ):
        child.record_exception(ValueError("nope"))
        child.set_status(Status(StatusCode.ERROR, "nope"))

    body = encode_spans(memory.spans)
    [resource] = body["resourceSpans"]
    [scope] = resource["scopeSpans"]
    child_span, root_span = scope["spans"]

    assert scope["scope"] == {"name": "upbot-test", "version": "1.0"}
    assert len(root_span["traceId"]) == 32 and len(root_span["spanId"]) == 16
    assert "parentSpanId" not in root_span
    assert child_span["parentSpanId"] == root_span["spanId"]
    assert root_span["kind"] == 2
    assert child_span["kind"] == 1
    assert child_span["status"] == {"code": 2, "message": "nope"}
    assert {"key": "db.rows", "value": {"intValue": "3"}} in child_span["attributes"]
    assert {"key": "db.cached", "value": {"boolValue": False}} in child_span["attributes"]
    assert {"key": "ratio", "value": {"doubleValue": 0.5}} in child_span["attributes"]
    assert child_span["events"][0]["name"] == "exception"
    assert int(root_span["endTimeUnixNano"]) >= int(root_span["startTimeUnixNano"]) > 0


async def test_interaction_listeners_run_inside_the_interaction_span():
    """The tasks discord.py creates while parsing an interaction copy its span, like listeners do."""
    import asyncio
    from types import SimpleNamespace

    from helpers import FakeResponse, command_payload
    from opentelemetry import trace

    from upbot_discord.collectors.interactions import InteractionCollector
    from upbot_discord.gateway import GatewayHooks
    from upbot_discord.tracing import Tracing

    memory = Memory()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(memory))
    trace.set_tracer_provider(tracer_provider)
    tasks = []

    def parse_interaction_create(data):
        async def listener():
            with trace.get_tracer("bot").start_as_current_span("SELECT tickets"):
                pass

        tasks.append(asyncio.ensure_future(listener()))

    client = SimpleNamespace(
        _connection=SimpleNamespace(parsers={"INTERACTION_CREATE": parse_interaction_create})
    )
    collector = InteractionCollector(Tracing())
    GatewayHooks(client, collector, events=True, on_ready=lambda: None).register()

    client._connection.parsers["INTERACTION_CREATE"](command_payload())
    await asyncio.gather(*tasks)
    collector.on_request_start("", "1100000000000000001")
    await collector.on_request_end("1100000000000000001", None, FakeResponse(200, {"resource": {"type": 4}}))

    child, root = memory.spans

    assert root.name == "interaction /ticket"
    assert child.name == "SELECT tickets"
    assert child.parent is not None and child.parent.span_id == root.context.span_id
    assert trace.get_current_span().get_span_context().is_valid is False
