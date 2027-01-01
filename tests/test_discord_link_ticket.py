"""Only the player themselves can connect or disconnect their Discord
(cogs/discord_link.py, 7 Oct 2026). The host is a stand-in, so no real host
or Discord is needed.

Run from the bot folder:  python -m pytest tests/test_discord_link_ticket.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cogs import discord_link as L  # noqa: E402

ME = "76561198000000001"
SOMEONE_ELSE = "76561198000000002"
GOOD = "0123456789abcdef0123456789abcdef"


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def with_host(monkeypatch, answer):
    """Make the stand-in host answer every ticket question with `answer`."""
    asked = []

    async def owner(ticket):
        asked.append(ticket)
        return answer

    monkeypatch.setattr(L, "_ticket_owner", owner)
    monkeypatch.setattr(L, "REQUIRE_TICKET", True)
    return asked


def test_the_right_ticket_is_let_through(monkeypatch):
    with_host(monkeypatch, ME)
    assert run(L._caller_proved(ME, GOOD)) is None


def test_no_ticket_is_refused_without_asking_the_host(monkeypatch):
    asked = with_host(monkeypatch, ME)
    refused = run(L._caller_proved(ME, ""))
    assert refused is not None and refused[0] == 403
    assert asked == []


def test_a_ticket_made_for_another_player_is_refused(monkeypatch):
    with_host(monkeypatch, SOMEONE_ELSE)
    refused = run(L._caller_proved(ME, GOOD))
    assert refused is not None and refused[0] == 403


def test_a_used_or_unknown_ticket_is_refused(monkeypatch):
    with_host(monkeypatch, "")
    refused = run(L._caller_proved(ME, GOOD))
    assert refused is not None and refused[0] == 403


def test_host_down_means_try_again_not_let_through(monkeypatch):
    with_host(monkeypatch, None)
    refused = run(L._caller_proved(ME, GOOD))
    assert refused is not None and refused[0] == 503


def test_a_badly_shaped_ticket_never_reaches_the_host():
    assert run(L._ticket_owner("short")) == ""
    assert run(L._ticket_owner("Z" * 32)) == ""
    assert run(L._ticket_owner(GOOD + "0")) == ""


def test_the_switch_turns_the_check_off(monkeypatch):
    monkeypatch.setattr(L, "REQUIRE_TICKET", False)
    assert run(L._caller_proved(ME, "")) is None
