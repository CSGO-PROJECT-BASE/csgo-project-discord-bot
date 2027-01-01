"""12 Oct 2026. Stand-in server tests for /cs mod deletehistory (cogs/history_delete.py):
  - every text channel, voice chat, thread, archived thread and forum post is checked
  - only the chosen person's messages go; everyone else's stay
  - young messages go 100 at a time, old ones one by one
  - the day limit, the one-channel option and the Stop button
  - channels the bot cannot clean are skipped and listed, not crashed on
  - an archived thread is reopened only when Discord insists, then closed again
  - the audit log does not get one entry per deleted message
"""
import asyncio, itertools, os, sys
from datetime import datetime, timezone, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import discord

import shared
from cogs import history_delete as H

_ids = itertools.count(900000)
NOW = datetime.now(timezone.utc)
TARGET, OTHER = 111, 222


def run(coro):
    return asyncio.run(coro)


class Perms:
    def __init__(self, ok=True):
        self.view_channel = self.read_message_history = self.manage_messages = ok


class Author:
    def __init__(self, uid):
        self.id = uid


class Msg:
    def __init__(self, place, uid, age_days):
        self.id = next(_ids)
        self.place = place
        self.author = Author(uid)
        self.created_at = NOW - timedelta(days=age_days)

    async def delete(self):
        await self.place._delete([self], bulk=False)


class Store:
    """Shared bits for the fake channel types."""

    def _setup(self, guild, name, ok=True):
        self.guild, self.id, self.name = guild, next(_ids), name
        self._ok = ok
        self._msgs = []
        self.bulk_calls = []
        self.single_deletes = 0

    def add(self, uid, age_days):
        m = Msg(self, uid, age_days)
        self._msgs.append(m)
        return m

    def permissions_for(self, me):
        return Perms(self._ok)

    async def history(self, limit=None, after=None, oldest_first=False):
        for m in sorted(self._msgs, key=lambda m: m.created_at, reverse=not oldest_first):
            if after is None or m.created_at > after:
                yield m

    async def _delete(self, messages, bulk):
        if getattr(self, "archived", False) and getattr(self, "_refuse_while_archived", False):
            raise discord.HTTPException(FakeResp(400), {"code": H.THREAD_ARCHIVED, "message": "Thread is archived"})
        for m in messages:
            self._msgs.remove(m)
        if bulk:
            self.bulk_calls.append(len(messages))
        else:
            self.single_deletes += 1

    async def delete_messages(self, messages, reason=None):
        if any(m.created_at < NOW - timedelta(days=14) for m in messages):
            raise discord.HTTPException(FakeResp(400), {"code": 50034, "message": "too old"})
        await self._delete(list(messages), bulk=True)


class FakeResp:
    def __init__(self, status):
        self.status, self.reason = status, "x"


class Text(Store, discord.TextChannel):
    threads = []

    def __init__(self, guild, name, ok=True):
        self._setup(guild, name, ok)
        self.threads = []
        self.archived = []

    async def archived_threads(self, limit=None, private=False):
        for t in self.archived:
            if t.private == private:
                yield t


class Voice(Store, discord.VoiceChannel):
    def __init__(self, guild, name, ok=True):
        self._setup(guild, name, ok)


class Forum(discord.ForumChannel):
    threads = []

    def __init__(self, guild, name):
        self.guild, self.id, self.name = guild, next(_ids), name
        self.threads = []
        self.archived = []

    def permissions_for(self, me):
        return Perms(True)

    async def archived_threads(self, limit=None):
        for t in self.archived:
            yield t


class Thread(Store, discord.Thread):
    parent = None

    def __init__(self, guild, name, parent, archived=False, private=False, refuse_while_archived=False):
        self._setup(guild, name)
        self.parent = parent
        self.archived = archived
        self.private = private
        self._refuse_while_archived = refuse_while_archived
        self.edits = []

    async def edit(self, archived=None, **kw):
        self.edits.append(archived)
        self.archived = archived


class Guild:
    def __init__(self):
        self.id = 1
        self.me = object()
        self.text_channels, self.voice_channels, self.stage_channels, self.forums = [], [], [], []


class Mod:
    id = 5
    mention = "@mod"

    def __str__(self):
        return "mod"


def make_server():
    g = Guild()
    general = Text(g, "general")
    clips = Text(g, "clips")
    locked = Text(g, "staff-only", ok=False)
    voice = Voice(g, "Voice 1")
    forum = Forum(g, "help")
    g.text_channels = [general, clips, locked]
    g.voice_channels = [voice]
    g.forums = [forum]

    open_thread = Thread(g, "open thread", general)
    general.threads = [open_thread]
    old_thread = Thread(g, "old thread", general, archived=True, refuse_while_archived=True)
    private_thread = Thread(g, "private", general, archived=True, private=True)
    general.archived = [old_thread, private_thread]
    post = Thread(g, "how do I install", forum)
    forum.threads = [post]
    old_post = Thread(g, "old post", forum, archived=True)
    forum.archived = [old_post]

    # The target's messages: young and old, everywhere.
    for _ in range(150):
        general.add(TARGET, 1)        # 150 young -> 100 + 50 in two bulk deletes
    for _ in range(3):
        general.add(TARGET, 40)       # old -> one by one
    clips.add(TARGET, 2)
    locked.add(TARGET, 2)             # bot cannot clean this one
    voice.add(TARGET, 400)
    open_thread.add(TARGET, 1)
    old_thread.add(TARGET, 100)
    private_thread.add(TARGET, 5)
    post.add(TARGET, 3)
    old_post.add(TARGET, 200)
    # Someone else's messages must all stay.
    for place in (general, clips, voice, open_thread, old_thread, private_thread, post, old_post):
        place.add(OTHER, 1)
        place.add(OTHER, 50)
    return g, dict(general=general, clips=clips, locked=locked, voice=voice, forum=forum,
                   open_thread=open_thread, old_thread=old_thread, private_thread=private_thread,
                   post=post, old_post=old_post)


def target_left(places):
    return sum(1 for p in places.values() if hasattr(p, "_msgs") for m in p._msgs if m.author.id == TARGET)


def other_left(places):
    return sum(1 for p in places.values() if hasattr(p, "_msgs") for m in p._msgs if m.author.id == OTHER)


def test_finds_every_kind_of_place():
    g, p = make_server()
    places = run(H.places_to_check(g))
    names = {H._name(x) for x in places}
    assert names == {
        "#general", "#clips", "#staff-only", "#Voice 1",
        "#general > open thread", "#general > old thread", "#general > private",
        "#help > how do I install", "#help > old post",
    }
    # A forum itself has no messages, only its posts.
    assert "#help" not in names


def test_deletes_only_that_persons_messages_everywhere():
    g, p = make_server()
    job = H.DeleteJob(g, TARGET, "target", Mod())
    run(job.run())
    assert job.finished and not job.crashed
    # Everything gone apart from the channel the bot cannot clean.
    assert target_left(p) == 1 and len(p["locked"]._msgs) == 1
    assert job.skipped == ["#staff-only"]
    assert other_left(p) == 16
    assert job.found == job.deleted == 150 + 3 + 1 + 1 + 1 + 1 + 1 + 1 + 1
    assert job.failed == 0
    # Young ones in bulk (100 then 50), old ones singly.
    assert p["general"].bulk_calls == [100, 50]
    assert p["general"].single_deletes == 3
    assert p["voice"].single_deletes == 1


def test_archived_thread_reopened_only_when_needed_and_closed_again():
    g, p = make_server()
    job = H.DeleteJob(g, TARGET, "target", Mod())
    run(job.run())
    assert p["old_thread"].edits == [False, True]      # Discord refused, so reopened then closed
    assert p["old_thread"].archived is True
    assert p["old_post"].edits == []                    # Discord allowed it, so left alone


def test_day_limit():
    g, p = make_server()
    job = H.DeleteJob(g, TARGET, "target", Mod(), days=10)
    run(job.run())
    # Only messages younger than 10 days went.
    assert job.deleted == 150 + 1 + 1 + 1 + 1
    remaining_old = [m for x in p.values() if hasattr(x, "_msgs") for m in x._msgs
                     if m.author.id == TARGET and m.place is not p["locked"]]
    assert remaining_old and all(m.created_at < NOW - timedelta(days=10) for m in remaining_old)


def test_one_channel_only():
    g, p = make_server()
    job = H.DeleteJob(g, TARGET, "target", Mod(), only_channel=p["clips"])
    run(job.run())
    assert job.deleted == 1 and job.places_total == 1
    assert target_left(p) == 161 - 1


def test_stop_button():
    g, p = make_server()
    job = H.DeleteJob(g, TARGET, "target", Mod())
    job.stop_requested = True
    run(job.run())
    assert job.deleted == 0 and job.finished
    assert job.embed().title == "Message delete stopped by staff"


def test_progress_message_and_running_list():
    g, p = make_server()
    edits = []

    class Progress:
        async def edit(self, embed=None, view=None):
            edits.append((embed.title, view))

    job = H.DeleteJob(g, TARGET, "target", Mod())
    job.progress_message = Progress()
    H.running[job.key] = job
    run(job.run())
    assert job.key not in H.running
    title, view = edits[-1]
    assert title == "Message delete finished" and view is None
    fields = {f.name: f.value for f in job.embed().fields}
    assert fields["Messages deleted"] == f"{job.deleted} of {job.found} found"
    assert "#staff-only" in fields["Skipped 1 channel(s) the bot cannot read or clean"]


def test_audit_log_stays_quiet_for_these_deletes():
    g, p = make_server()
    m = p["clips"]._msgs[0]
    job = H.DeleteJob(g, TARGET, "target", Mod(), only_channel=p["clips"])
    run(job.run())
    assert shared.is_quiet_delete(m.id)
    assert not shared.is_quiet_delete(m.id)       # used once
    assert not shared.is_quiet_delete(123)        # ordinary deletes still logged


def test_command_is_registered():
    from cogs import moderation
    names = [c.name for c in moderation.mod_group.commands]
    assert "deletehistory" in names
    cmd = next(c for c in moderation.mod_group.commands if c.name == "deletehistory")
    params = {p.name: p for p in cmd.parameters}
    assert set(params) == {"user", "user_id", "days", "channel", "reason"}
    assert not any(p.required for p in params.values())
