"""11 Nov 2026: Steam links are kept as Steam64 ids, which never change
(the owner: "Convert it to their steam 64 id cause that never changes").

  * steam64_for() turns any way of writing a Steam account into a Steam64 id
  * approving a player saves the join form's Steam account as a Steam64 id,
    or saves nothing (and says so in the verification log)
  * stored links that are not Steam64 ids are converted once at start-up
  * /cs unlink is gone (as /cs link is)

No real Steam or Discord is used."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import storage  # noqa: E402
from cogs import profiles as P  # noqa: E402
from shared import cs  # noqa: E402
from tests import test_flow as F  # noqa: E402

ID = "76561198000000042"


def fake_resolver(monkeypatch, answers, calls=None):
    """resolve_steam_input stand-in: link text -> Steam64 id (or None)."""
    async def resolve(raw):
        if calls is not None:
            calls.append(raw)
        if raw == "boom":
            raise RuntimeError("odd answer")
        return answers.get(raw), None
    monkeypatch.setattr(P, "resolve_steam_input", resolve)


def s64(value):
    return asyncio.run(P.steam64_for(value))


def test_steam64_for_every_way_of_writing_an_account(monkeypatch):
    calls = []
    fake_resolver(monkeypatch, {
        "https://steamcommunity.com/id/exampleplayer/": ID,
        "https://steamcommunity.com/profiles/76561198000000042": ID,
    }, calls)
    assert s64(ID) == ID
    assert s64(int(ID)) == ID
    assert s64("  " + ID + " ") == ID
    # STEAM_0:1:12345 and [U:1:24691] are the same account, worked out without Steam.
    assert s64("STEAM_0:1:12345") == str(P.STEAM_ID_BASE + 24691)
    assert s64("[U:1:24691]") == str(P.STEAM_ID_BASE + 24691)
    assert calls == []
    assert s64("https://steamcommunity.com/id/exampleplayer/") == ID
    assert s64("exampleplayer") == ID                     # just the custom name
    assert s64("https://steamcommunity.com/profiles/76561198000000042") == ID
    assert s64("https://steamcommunity.com/id/nobody/") is None
    assert s64("boom") is None                     # Steam answering oddly never raises
    for nothing in (None, "", True, "!!"):
        assert s64(nothing) is None


def test_resolver_answer_that_is_not_steam64_is_refused(monkeypatch):
    fake_resolver(monkeypatch, {"https://steamcommunity.com/id/odd/": "12345"})
    assert s64("odd") is None


def _approve(monkeypatch, typed):
    g, m, cog = F.setup()
    storage.data["verification"]["config"]["log_channel_id"] = 10
    storage.data["players"].pop("555", None)
    storage.data["verification"]["records"]["555"] = {"steam_id": typed, "steam_name": "Tester",
                                                       "answers": {}, "submitted_at": 1}
    async def no_invite(self, member, rec):
        return {"error": "test"}
    monkeypatch.setattr(F.V.Verification, "fetch_invite", no_invite)
    out = asyncio.run(cog.approve(g, "555", F.Member(1, g)))   # approved by hand by a staff member
    return g, out


def test_approval_saves_the_steam64_id_not_the_link(monkeypatch):
    fake_resolver(monkeypatch, {"https://steamcommunity.com/id/exampleplayer/": ID})
    _approve(monkeypatch, "https://steamcommunity.com/id/exampleplayer/")
    player = storage.data["players"]["555"]
    assert player["steam_id"] == ID
    assert player["steam_link_verified"] is False      # still never renames or gets a role
    assert not storage.is_proven_link(player)


def test_approval_saves_no_link_when_it_cannot_be_worked_out(monkeypatch):
    fake_resolver(monkeypatch, {})
    g, _ = _approve(monkeypatch, "https://steamcommunity.com/id/gone/")
    assert not (storage.data["players"].get("555") or {}).get("steam_id")
    log = [msg.content for msg, _view in g.chans[10].sent]
    assert any("could not be turned into a Steam64 id" in line for line in log), log


def test_stored_links_are_converted_once_and_the_rest_left_alone(monkeypatch):
    calls = []
    fake_resolver(monkeypatch, {"https://steamcommunity.com/id/exampleplayer/": ID}, calls)
    monkeypatch.setattr(P, "CONVERT_PAUSE_SECONDS", 0)
    monkeypatch.setattr(P, "save_data", lambda _data: None)
    storage.data.pop("steam_link_ids", None)
    storage.data["players"].clear()
    storage.data["players"].update({
        "1": {"steam_id": ID, "steam_link_verified": True},                     # fine already
        "2": {"steam_id": "https://steamcommunity.com/id/exampleplayer/", "steam_name": "E",
              "steam_link_verified": False},                                     # link -> id
        "3": {"steam_id": "STEAM_0:0:5", "discord_username": "old"},              # old format -> id
        "4": {"steam_id": "https://steamcommunity.com/id/gone/", "cs_name": "X"},  # cannot be done
        "5": {"steam_id": None},
        "6": {"steam_id": int(ID)},                                              # a number, not text
    })
    result = asyncio.run(P.convert_stored_links())
    players = storage.data["players"]
    assert players["1"] == {"steam_id": ID, "steam_link_verified": True}
    assert players["2"] == {"steam_id": ID, "steam_name": "E", "steam_link_verified": False}
    assert players["3"]["steam_id"] == str(P.STEAM_ID_BASE + 10) and players["3"]["discord_username"] == "old"
    assert players["4"] == {"steam_id": "https://steamcommunity.com/id/gone/", "cs_name": "X"}
    assert players["5"] == {"steam_id": None}
    assert players["6"]["steam_id"] == ID
    assert sorted(result["converted"]) == ["2", "3", "6"] and result["left"] == ["4"]
    # The next start-up does not ask Steam about the one that could not be done.
    calls.clear()
    again = asyncio.run(P.convert_stored_links())
    assert again == {"converted": [], "left": []} and calls == []


def test_cs_unlink_command_is_gone():
    names = {c.qualified_name for c in cs.walk_commands()}
    assert "cs unlink" not in names and "cs link" not in names
    assert not hasattr(P.Profiles, "unlink")
