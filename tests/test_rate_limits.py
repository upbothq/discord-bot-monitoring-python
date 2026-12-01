from helpers import FakeResponse

from upbot_discord.collectors.guild_issues import GuildIssueCollector
from upbot_discord.collectors.rate_limits import RateLimitCollector
from upbot_discord.context import DiscordContext, current_context


async def test_429_is_counted_per_route_and_as_invalid():
    collector = RateLimitCollector()
    headers = {"X-RateLimit-Scope": "user", "X-RateLimit-Reset-After": "1.25"}

    await collector.on_response("post", "/channels/:id/messages", FakeResponse(429, {}, headers))
    await collector.on_response("POST", "/channels/:id/messages", FakeResponse(429, {}, headers))

    rate_limits, invalid = collector.snapshot()

    assert rate_limits == [
        {
            "route": "/channels/:id/messages",
            "method": "POST",
            "scope": "user",
            "global": False,
            "hits": 2,
            "max_retry_after_ms": 1250,
        }
    ]
    assert invalid == 2


async def test_global_and_shared_429():
    collector = RateLimitCollector()

    await collector.on_response(
        "GET", "/users/@me", FakeResponse(429, {}, {"X-RateLimit-Global": "true", "Retry-After": "3"})
    )
    await collector.on_response(
        "PUT", "/channels/:id/pins/:id", FakeResponse(429, {}, {"X-RateLimit-Scope": "shared"})
    )

    rate_limits, invalid = collector.snapshot()

    assert rate_limits[0]["route"] == "global"
    assert rate_limits[0]["global"] is True
    assert rate_limits[0]["max_retry_after_ms"] == 3000
    assert rate_limits[1]["scope"] == "shared"
    # Shared rate limits do not count towards the Cloudflare ban
    assert invalid == 1


async def test_403_in_a_guild_context_is_a_guild_issue():
    issues = GuildIssueCollector()
    collector = RateLimitCollector()
    collector.issues = issues
    token = current_context.set(
        DiscordContext(guild_id="1200000000000000001", type="event", name="member_join")
    )

    try:
        await collector.on_response(
            "PUT", "/guilds/:id/members/:id/roles/:id", FakeResponse(403, {"code": 50013})
        )
    finally:
        current_context.reset(token)

    await collector.on_response("POST", "/channels/:id/messages", FakeResponse(403, {"code": 50001}))

    assert issues.snapshot() == [
        {
            "guild_id": "1200000000000000001",
            "type": "event",
            "name": "member_join",
            "route": "PUT /guilds/:id/members/:id/roles/:id",
            "code": "50013",
            "count": 1,
            "app_permissions": None,
        }
    ]
    assert collector.snapshot()[1] == 2


async def test_successful_responses_are_ignored():
    collector = RateLimitCollector()
    await collector.on_response("GET", "/users/@me", FakeResponse(200, {}))

    assert collector.snapshot() == ([], 0)


async def test_exhausted_bucket_is_a_rate_limit_wait():
    collector = RateLimitCollector()
    exhausted = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "0.250"}

    await collector.on_response(
        "PUT", "/channels/:id/messages/:id/reactions/:reaction/@me", FakeResponse(204, None, exhausted)
    )
    await collector.on_response(
        "POST",
        "/channels/:id/messages",
        FakeResponse(200, {}, {"X-RateLimit-Remaining": "3", "X-RateLimit-Reset-After": "1"}),
    )

    rate_limits, invalid = collector.snapshot()

    assert rate_limits == [
        {
            "route": "/channels/:id/messages/:id/reactions/:reaction/@me",
            "method": "PUT",
            "scope": "user",
            "global": False,
            "hits": 1,
            "max_retry_after_ms": 250,
        }
    ]
    # Waiting is not an invalid request
    assert invalid == 0
