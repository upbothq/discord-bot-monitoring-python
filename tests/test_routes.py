from yarl import URL

from upbot_discord.routes import api_path, interaction_callback, normalize_route, webhook_token


def test_api_path_keeps_discord_rest_calls_only():
    assert api_path(URL("https://discord.com/api/v10/channels/123/messages")) == "/channels/123/messages"
    assert api_path(URL("https://discord.com/api/channels/1")) == "/channels/1"
    assert api_path(URL("wss://gateway.discord.gg/?v=10")) is None
    assert api_path(URL("https://example.com/api/v10/users/@me")) is None


def test_normalize_route_names_routes_like_discord_js():
    assert normalize_route("/channels/123456789012345678/messages") == "/channels/:id/messages"
    assert (
        normalize_route("/channels/123456789012345678/messages/223456789012345678/reactions/%F0%9F%91%8D/@me")
        == "/channels/:id/messages/:id/reactions/:reaction/@me"
    )
    assert (
        normalize_route("/interactions/123456789012345678/tok3n/callback")
        == "/interactions/:id/:token/callback"
    )
    assert (
        normalize_route("/webhooks/123456789012345678/tok3n/messages/@original")
        == "/webhooks/:id/:token/messages/@original"
    )
    assert normalize_route("/users/@me") == "/users/@me"


def test_interaction_routes():
    assert interaction_callback("/interactions/123456789012345678/tok3n/callback") == "123456789012345678"
    assert interaction_callback("/interactions/123456789012345678/tok3n") is None
    assert webhook_token("/webhooks/123456789012345678/tok3n/messages/@original") == "tok3n"
    assert webhook_token("/webhooks/123456789012345678/tok3n") == "tok3n"
    assert webhook_token("/channels/1/messages") is None
