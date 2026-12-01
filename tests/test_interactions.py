import asyncio

from helpers import FakeResponse, command_payload

from upbot_discord.collectors.guild_issues import GuildIssueCollector
from upbot_discord.collectors.histogram import LATENCY_BUCKETS_MS
from upbot_discord.collectors.interactions import InteractionCollector, default_normalize_custom_id

CALLBACK = "1100000000000000001"
TOKEN = "aW50ZXJhY3Rpb24tdG9rZW4"


def test_classify_names_commands_and_components():
    collector = InteractionCollector()

    assert collector.classify(command_payload(subcommand="create")) == ("chat_input", "/ticket create")
    assert collector.classify(
        {
            "type": 2,
            "data": {
                "name": "admin",
                "type": 1,
                "options": [{"type": 2, "name": "roles", "options": [{"type": 1, "name": "add"}]}],
            },
        }
    ) == ("chat_input", "/admin roles add")
    assert collector.classify({"type": 2, "data": {"name": "Report", "type": 3}}) == (
        "message_context",
        "Report",
    )
    assert collector.classify({"type": 4, "data": {"name": "search", "type": 1}}) == (
        "autocomplete",
        "/search",
    )
    assert collector.classify(
        {"type": 3, "data": {"component_type": 2, "custom_id": "ticket:close:123456789"}}
    ) == (
        "button",
        "ticket:close:*",
    )
    assert collector.classify({"type": 3, "data": {"component_type": 3, "custom_id": "menu"}}) == (
        "select_menu",
        "menu",
    )
    assert collector.classify({"type": 5, "data": {"custom_id": "feedback"}}) == ("modal", "feedback")
    assert collector.classify({"type": 1}) is None


def test_default_normalize_custom_id():
    assert default_normalize_custom_id("vote:5f0b5c1e-8d2a-4c3b-9e1f-0a1b2c3d4e5f") == "vote:*"
    assert default_normalize_custom_id("page:2") == "page:2"
    assert default_normalize_custom_id("user:123456789012345678") == "user:*"


async def test_acknowledged_interaction_records_its_latency():
    collector = InteractionCollector()
    collector.track(command_payload())
    collector.on_request_start("", CALLBACK)
    await collector.on_request_end(CALLBACK, None, FakeResponse(200, {"resource": {"type": 4}}))

    [aggregate] = collector.snapshot()

    assert aggregate["type"] == "chat_input"
    assert aggregate["name"] == "/ticket"
    assert aggregate["calls"] == 1
    assert aggregate["errors"] == 0
    assert aggregate["unanswered"] == 0
    assert sum(aggregate["latency_buckets"]) == 1
    assert len(aggregate["latency_buckets"]) == len(LATENCY_BUCKETS_MS) + 1
    assert collector.snapshot() == []


async def test_interaction_without_response_is_unanswered():
    collector = InteractionCollector(ack_deadline=0.05)
    collector.track(command_payload())
    await asyncio.sleep(0.3)

    [aggregate] = collector.snapshot()

    assert aggregate["unanswered"] == 1
    assert sum(aggregate["latency_buckets"]) == 0


async def test_failed_response_counts_its_error_code_per_guild():
    issues = GuildIssueCollector()
    collector = InteractionCollector()
    collector.issues = issues
    collector.track(command_payload())
    collector.on_request_start("", CALLBACK)
    await collector.on_request_end(
        CALLBACK, None, FakeResponse(404, {"code": 10062, "message": "Unknown interaction"})
    )

    [aggregate] = collector.snapshot()

    assert aggregate["errors"] == 1
    assert aggregate["error_codes"] == {"10062": 1}
    assert issues.snapshot() == [
        {
            "guild_id": "1200000000000000001",
            "type": "chat_input",
            "name": "/ticket",
            "route": "interaction response",
            "code": "10062",
            "count": 1,
            "app_permissions": "2048",
        }
    ]


async def test_failed_follow_up_counts_as_an_error():
    collector = InteractionCollector()
    collector.track(command_payload())
    collector.on_request_start("", CALLBACK)
    await collector.on_request_end(CALLBACK, None, FakeResponse(200, {"resource": {"type": 5}}))
    await collector.on_request_end(None, TOKEN, FakeResponse(403, {"code": 50013}))

    [aggregate] = collector.snapshot()

    assert aggregate["errors"] == 1
    assert aggregate["error_codes"] == {"50013": 1}


async def test_restore_merges_unsent_metrics():
    collector = InteractionCollector()
    collector.track(command_payload())
    first = collector.snapshot()
    collector.track(command_payload(interaction_id="1100000000000000002", token="other"))
    collector.restore(first)

    [aggregate] = collector.snapshot()

    assert aggregate["calls"] == 2


async def test_disabled_collector_ignores_interactions():
    collector = InteractionCollector()
    collector.enabled = False

    assert collector.track(command_payload()) is None
    assert collector.snapshot() == []
