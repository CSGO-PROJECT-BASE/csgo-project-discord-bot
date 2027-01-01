"""23 Dec 2026: the private low disk warning (cogs/disk_warning.py)."""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord  # noqa: E402
import pytest  # noqa: E402

import host_api  # noqa: E402
import storage  # noqa: E402
from cogs import disk_warning as D  # noqa: E402

GB = D.GB


class Owner:
    def __init__(self):
        self.dms = []
        self.down = False

    async def send(self, text, **_kw):
        if self.down:
            raise discord.HTTPException(types.SimpleNamespace(status=503, reason="Service Unavailable"), "down")
        self.dms.append(text)


class Guild:
    def __init__(self, owner, ours=True):
        self.owner_id = 1
        self.owner = owner
        self.ours = ours

    def get_member(self, member_id):
        return self.owner if member_id == 1 else None

    def get_role(self, role_id):
        return object() if self.ours and role_id == storage.OWNER_ROLE_ID else None


@pytest.fixture
def world(monkeypatch):
    storage.data.pop("disk_warning", None)
    monkeypatch.setattr(D, "save_data", lambda _d: None)
    owner = Owner()
    cog = D.DiskWarning(types.SimpleNamespace(guilds=[Guild(owner)]))
    disk = {"free": 50 * GB, "total": 100 * GB, "features": ["disk_space"], "up": True, "calls": []}

    async def call(method, path, payload=None, quiet=False):
        disk["calls"].append(path)
        if not disk["up"]:
            return False, {}, "Couldn't reach the host just now."
        if path == "features":
            return True, {"ok": True, "features": disk["features"]}, ""
        return True, {"ok": True, "readAt": 1, "drives": [
            {"drive": "C", "freeBytes": disk["free"], "totalBytes": disk["total"]},
            {"drive": "D", "freeBytes": 1, "totalBytes": 10 * GB}]}, ""
    monkeypatch.setattr(host_api, "call", call)
    host_api._features.update(at=0.0, set=frozenset())
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(D.time, "time", lambda: clock["now"])
    yield types.SimpleNamespace(cog=cog, owner=owner, disk=disk, clock=clock)
    host_api._features.update(at=0.0, set=frozenset())


def once(world):
    return asyncio.run(world.cog.check_once())


def test_plenty_of_space_says_nothing(world):
    assert once(world) is None and world.owner.dms == []


def test_low_then_very_low_then_fine_again_each_once(world):
    world.disk["free"] = 15 * GB
    assert once(world) == "low" and "15.0 GB free" in world.owner.dms[-1]
    assert once(world) is None                               # an hour later: nothing new
    world.disk["free"] = 8 * GB
    assert once(world) == "very_low" and "VERY low" in world.owner.dms[-1]
    assert once(world) is None
    world.disk["free"] = 15 * GB                             # some cleared, still low: no new message
    assert once(world) is None
    world.disk["free"] = int(20.5 * GB)                      # just over 20 GB: not fine yet
    assert once(world) is None
    world.disk["free"] = 30 * GB
    assert once(world) == "fine" and "fine again" in world.owner.dms[-1]
    assert once(world) is None
    assert len(world.owner.dms) == 3


def test_full_disk_is_very_low(world):
    world.disk["free"] = 0
    assert once(world) == "very_low" and "0.0 GB free" in world.owner.dms[-1]


def test_still_low_after_a_week_reminds_once_a_week(world):
    world.disk["free"] = 12 * GB
    assert once(world) == "low"
    world.clock["now"] += 6 * 86400
    assert once(world) is None
    world.clock["now"] += 86400
    assert once(world) == "remind" and "a week on" in world.owner.dms[-1]
    world.clock["now"] += 3600
    assert once(world) is None


def test_discord_down_marks_nothing_and_tries_again(world):
    world.disk["free"] = 15 * GB
    world.owner.down = True
    assert once(world) is None and D.store()["level"] == "ok"
    world.owner.down = False
    assert once(world) == "low" and len(world.owner.dms) == 1


def test_an_old_host_or_a_host_down_does_nothing(world):
    world.disk["free"] = 1 * GB
    world.disk["features"] = ["invite_check_state"]
    assert once(world) is None and "disk" not in world.disk["calls"]
    host_api._features.update(at=0.0, set=frozenset())
    world.disk["up"] = False
    assert once(world) is None and world.owner.dms == []


@pytest.mark.parametrize("bad", [
    {"drives": []}, {"drives": [{"drive": "C", "freeBytes": "5", "totalBytes": 10}]},
    {"drives": [{"drive": "C", "freeBytes": 11, "totalBytes": 10}]}, {"drives": [{"drive": "C", "freeBytes": True, "totalBytes": 10}]},
    {"drives": "x"}, [],
])
def test_a_strange_answer_is_never_a_warning(bad):
    assert D.drive_from(bad) is None


def test_only_the_owner_gets_it_and_nothing_is_logged_with_figures(world, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    world.disk["free"] = 5 * GB
    world.owner.down = True
    once(world)
    world.owner.down = False
    once(world)
    assert len(world.owner.dms) == 1 and "Only you get this" in world.owner.dms[0]
    assert "GB" not in caplog.text and "disk" not in caplog.text.lower()


def test_it_never_deletes_anything():
    text = open(D.__file__, encoding="utf-8").read()
    for word in ("os.remove", "unlink", "rmtree", "DELETE", "delete("):
        assert word not in text


def test_another_server_listed_first_never_gets_it(world):
    stranger = Owner()
    world.cog.bot.guilds.insert(0, Guild(stranger, ours=False))
    world.disk["free"] = 5 * GB
    assert once(world) == "very_low"
    assert stranger.dms == [] and len(world.owner.dms) == 1


def test_no_server_of_ours_sends_nothing_and_logs_once(world, monkeypatch):
    stranger = Owner()
    world.cog.bot.guilds[:] = [Guild(stranger, ours=False)]
    said = []
    monkeypatch.setattr(D.botlog, "event", lambda text: said.append(text))
    world.disk["free"] = 5 * GB
    assert once(world) is None and once(world) is None
    assert stranger.dms == [] and D.store()["level"] == "ok"
    assert len(said) == 1 and "GB" not in said[0] and "disk" not in said[0].lower()
