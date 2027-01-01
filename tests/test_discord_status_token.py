"""11 Nov 2026: who may read a player's Discord link (cogs/discord_link.py).

GET /v1/discord/status used to answer anyone who knew a Steam id. With
DISCORD_STATUS_TOKEN in .env only the community host (which holds the same
password) gets an answer; without the line the old open route keeps working,
so the owner can update the host and launchers first. GET /v1/discord/links
(every proven link, for the host's daily copy) only exists with the password.

Driven against a real aiohttp server on a free local port, with the bot's
stored players made up, so no Discord or host is needed.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import storage  # noqa: E402
import webapp  # noqa: E402
from cogs import discord_link as L  # noqa: E402

PASSWORD = "a-long-random-password-for-the-tests-only"
PROVEN = "76561198000000101"
TYPED = "76561198000000202"


def players():
    storage.data["players"].clear()
    storage.data["players"]["1001"] = {"steam_id": PROVEN, "steam_link_verified": True,
                                       "discord_username": "Proven Player"}
    storage.data["players"]["2002"] = {"steam_id": TYPED, "steam_link_verified": False}


async def _serve(monkeypatch, token, oauth=True):
    """A fresh shared web app with the link cog's routes on it."""
    monkeypatch.setattr(webapp, "_app", web.Application())
    monkeypatch.setattr(L, "STATUS_TOKEN", token)
    monkeypatch.setattr(L, "_register_name_sync", lambda bot: None)
    monkeypatch.setattr(L, "CLIENT_ID", "id" if oauth else None)
    monkeypatch.setattr(L, "CLIENT_SECRET", "secret" if oauth else None)
    monkeypatch.setattr(L, "REDIRECT_URI", "https://example.invalid/v1/discord/callback" if oauth else None)
    await L.setup_cog(object())
    client = TestClient(TestServer(webapp.get_app()))
    await client.start_server()
    return client


def ask(monkeypatch, token, path, headers=None, oauth=True):
    async def go():
        client = await _serve(monkeypatch, token, oauth)
        try:
            response = await client.get(path, headers=headers or {})
            text = await response.text()
            try:
                import json
                body = json.loads(text)
            except ValueError:
                body = text
            return response.status, body
        finally:
            await client.close()
    return asyncio.new_event_loop().run_until_complete(go())


BEARER = {"Authorization": f"Bearer {PASSWORD}"}


def test_status_without_the_password_is_refused(monkeypatch):
    players()
    status, body = ask(monkeypatch, PASSWORD, f"/v1/discord/status?steamId={PROVEN}")
    assert status == 401 and body == {"ok": False, "error": "unauthorized"}
    # A wrong password, or one sent without "Bearer", is the same.
    for headers in ({"Authorization": "Bearer nope"}, {"Authorization": PASSWORD},
                    {"Authorization": "Bearer " + PASSWORD + "x"}):
        status, _ = ask(monkeypatch, PASSWORD, f"/v1/discord/status?steamId={PROVEN}", headers)
        assert status == 401


def test_status_with_the_password_answers_as_before(monkeypatch):
    players()
    status, body = ask(monkeypatch, PASSWORD, f"/v1/discord/status?steamId={PROVEN}", BEARER)
    assert status == 200
    assert body == {"linked": True, "discordUserId": "1001", "discordUsername": "Proven Player"}
    status, body = ask(monkeypatch, PASSWORD, f"/v1/discord/status?steamId={TYPED}", BEARER)
    assert status == 200 and body["linked"] is False and body["discordUserId"] == ""


def test_without_the_env_line_the_route_stays_open_for_the_switch_over(monkeypatch):
    players()
    status, body = ask(monkeypatch, "", f"/v1/discord/status?steamId={PROVEN}")
    assert status == 200 and body["linked"] is True


def test_the_password_is_checked_before_anything_else(monkeypatch):
    players()
    # Even a bad Steam id gets 401 first, so nothing can be learned without it.
    status, _ = ask(monkeypatch, PASSWORD, "/v1/discord/status?steamId=abc")
    assert status == 401
    # And the "linking switched off" answer is behind the password too.
    status, _ = ask(monkeypatch, PASSWORD, f"/v1/discord/status?steamId={PROVEN}", oauth=False)
    assert status == 401
    status, _ = ask(monkeypatch, PASSWORD, f"/v1/discord/status?steamId={PROVEN}", BEARER, oauth=False)
    assert status == 503


def test_links_list_needs_the_password_and_has_only_proven_links(monkeypatch):
    players()
    status, _ = ask(monkeypatch, PASSWORD, "/v1/discord/links")
    assert status == 401
    status, body = ask(monkeypatch, PASSWORD, "/v1/discord/links", BEARER)
    assert status == 200 and body["ok"] is True
    assert body["links"] == [{"steamId": PROVEN, "discordUserId": "1001",
                              "discordUsername": "Proven Player"}]


def test_links_list_does_not_exist_without_the_env_line(monkeypatch):
    players()
    status, _ = ask(monkeypatch, "", "/v1/discord/links", BEARER)
    assert status == 404


def test_non_ascii_authorization_header_is_a_plain_401(monkeypatch):
    players()
    status, _ = ask(monkeypatch, PASSWORD, f"/v1/discord/status?steamId={PROVEN}",
                    {"Authorization": "Bearer café"})
    assert status == 401

