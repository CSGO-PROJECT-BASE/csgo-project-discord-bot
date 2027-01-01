"""Social post reward (18 Nov 2026): social_check.py and cogs/social_rewards.py."""
import asyncio
import time
from types import SimpleNamespace

import pytest

import social_check as sc
from cogs import social_rewards as sr
from cogs import social_rules
from storage import data


# ----------------------------------------------------------------------------
# Links
# ----------------------------------------------------------------------------

@pytest.mark.parametrize("url,site,post_id", [
    ("https://www.tiktok.com/@kiwi/video/7300000000000000001?is_from_webapp=1", "tiktok", "7300000000000000001"),
    ("tiktok.com/@kiwi/photo/7300000000000000002", "tiktok", "7300000000000000002"),
    ("https://youtube.com/shorts/dQw4w9WgXcQ?si=abc", "youtube", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=3", "youtube", "dQw4w9WgXcQ"),
    ("https://youtu.be/dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ"),
    ("https://x.com/kiwi/status/1858000000000000000", "x", "1858000000000000000"),
    ("https://twitter.com/kiwi/status/1858000000000000000?s=20", "x", "1858000000000000000"),
    ("https://www.instagram.com/reel/DCaBcDeFgHi/?igsh=xyz", "instagram", "DCaBcDeFgHi"),
    ("<https://www.instagram.com/p/DCaBcDeFgHi/>", "instagram", "DCaBcDeFgHi"),
])
def test_post_links_are_read(url, site, post_id):
    parsed = sc.parse_post_url(url)
    assert parsed is not None
    assert parsed[0] == site
    assert parsed[1] == post_id


@pytest.mark.parametrize("url", [
    "", "hello", "https://www.tiktok.com/@kiwi", "https://www.youtube.com/@kiwi", "https://x.com/kiwi",
    "https://example.com/video/7300000000000000001", "https://www.youtube.com/watch?v=short",
])
def test_not_a_post(url):
    assert sc.parse_post_url(url) is None


def test_short_tiktok_links_are_spotted():
    assert sc.is_short_tiktok("https://vm.tiktok.com/ZMabc123/")
    assert sc.is_short_tiktok("https://www.tiktok.com/t/ZTabc123/")
    assert not sc.is_short_tiktok("https://www.tiktok.com/@kiwi/video/7300000000000000001")


def test_post_ref_is_safe_for_the_host_and_website():
    ref = sc.post_ref("instagram", "DCa-Bc_DeFgHi")
    assert ref == "social-instagram-DCa-Bc_DeFgHi"
    assert len(sc.post_ref("tiktok", "7" * 19)) <= 64


def test_post_times_come_from_the_ids():
    # A TikTok id made at a known second: the second sits in the top 32 bits.
    made = 1763500000
    assert sc.tiktok_time(str(made << 32 | 12345)) == made
    # X: milliseconds since 4 Nov 2010, from bit 22 up.
    ms = 1763500000123
    assert sc.x_time(str((ms - 1288834974657) << 22)) == ms // 1000
    assert sc.tiktok_time("nope") == 0


def test_instagram_time_from_the_code():
    ms = 1763500000000
    number = (ms - 1314220021721) << 23
    code = ""
    while number:
        code = sc._IG_ALPHABET[number % 64] + code
        number //= 64
    assert abs(sc.instagram_time(code) - ms // 1000) <= 1
    assert sc.instagram_time("AAAAA") == 0  # nonsense is not trusted


@pytest.mark.parametrize("site,typed,expected", [
    ("tiktok", "@Kiwi.CS", "kiwi.cs"),
    ("tiktok", "https://www.tiktok.com/@kiwi.cs?lang=en", "kiwi.cs"),
    ("x", "https://x.com/KiwiCS", "kiwics"),
    ("youtube", "@KiwiCS", "@kiwics"),
    ("youtube", "https://www.youtube.com/@KiwiCS/shorts", "@kiwics"),
    ("youtube", "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv", "UCabcdefghijklmnopqrstuv"),
    ("instagram", "instagram.com/kiwi_cs/", "kiwi_cs"),
    ("tiktok", "has spaces", ""),
    ("tiktok", "", ""),
])
def test_handles(site, typed, expected):
    assert sc.clean_handle(site, typed) == expected


@pytest.mark.parametrize("caption,hashtag,label", [
    ("#ad clutch on mirage #csgoproject #csgo", True, True),
    ("Ad | 1v3 with the USP #CsgoProject", True, True),
    ("🔥 #AD ace #csgoproject", True, True),
    ("ace on mirage #csgoproject #ad", True, False),   # the label is buried at the end
    ("#ad ace #csgoproject2 #csgo", False, True),      # a different hashtag
    ("#adventure time #csgoproject", True, False),
])
def test_caption_rules(caption, hashtag, label):
    assert sc.has_hashtag(caption) is hashtag
    assert sc.has_ad_label(caption) is label


# ----------------------------------------------------------------------------
# Reading and checking a post
# ----------------------------------------------------------------------------

def fresh_ig_code(seconds_ago=60):
    number = (int((time.time() - seconds_ago) * 1000) - 1314220021721) << 23
    code = ""
    while number:
        code = sc._IG_ALPHABET[number % 64] + code
        number //= 64
    return code


def fresh_tiktok_id(seconds_ago=60):
    return str(int(time.time() - seconds_ago) << 32 | 777)


def test_a_good_tiktok_post_passes():
    info = sc.PostInfo("tiktok", fresh_tiktok_id(), "u")
    sc.apply_tiktok(info, {"title": "#ad 4k on Anubis #csgoproject", "author_unique_id": "kiwi.cs"})
    assert sc.check_post(info, "kiwi.cs") == []


def test_every_problem_is_listed():
    info = sc.PostInfo("tiktok", fresh_tiktok_id(seconds_ago=3 * 86400), "u")
    sc.apply_tiktok(info, {"title": "4k on Anubis", "author_unique_id": "someoneelse"})
    wrong = " ".join(sc.check_post(info, "kiwi.cs"))
    assert "@someoneelse" in wrong
    assert "#csgoproject" in wrong
    assert "#ad" in wrong
    assert "24 hours" in wrong


def test_x_post_text_and_author():
    info = sc.PostInfo("x", "1", "u")
    sc.apply_x(info, {
        "author_url": "https://twitter.com/KiwiCS",
        "html": '<blockquote class="twitter-tweet"><p lang="en" dir="ltr">#ad clutch &amp; ace '
                '<a href="https://twitter.com/hashtag/csgoproject">#csgoproject</a></p>&mdash; Kiwi</blockquote>',
    })
    assert info.author == "kiwics"
    assert sc.has_hashtag(info.text) and sc.has_ad_label(info.text)


def test_youtube_author_from_the_channel_link():
    info = sc.PostInfo("youtube", "dQw4w9WgXcQ", "u")
    sc.apply_youtube(info, {"title": "#ad ace #csgoproject", "author_name": "Kiwi",
                            "author_url": "https://www.youtube.com/@KiwiCS"})
    assert info.author == "@kiwics"
    assert info.posted_at == 0  # unknown without an API key
    assert sc.check_post(info, "@kiwics") == []


def test_youtube_api_adds_the_description_and_time():
    info = sc.PostInfo("youtube", "dQw4w9WgXcQ", "u")
    sc.apply_youtube(info, {"title": "#ad ace", "author_url": "https://www.youtube.com/@KiwiCS"})
    sc.apply_youtube_api(info, {"items": [{"snippet": {"title": "#ad ace", "description": "#csgoproject",
                                                       "publishedAt": "2026-11-18T20:00:00Z",
                                                       "channelId": "UCabcdefghijklmnopqrstuv"}}]})
    assert sc.has_hashtag(info.text)
    assert info.posted_at == 1795032000


# ----------------------------------------------------------------------------
# The cog: linking, claiming, removing
# ----------------------------------------------------------------------------

PLAYER = 111111111111111111
OTHER = 222222222222222222
STEAM = "76561198000000001"


@pytest.fixture(autouse=True)
def clean_store(monkeypatch):
    data[sr.STORE_KEY] = {}
    data.setdefault("players", {})
    data["players"][str(PLAYER)] = {"steam_id": STEAM, "steam_link_verified": True, "discord_username": "kiwi"}
    monkeypatch.setattr(sr, "save_data", lambda *_: None)
    monkeypatch.setattr(social_rules, "save_data", lambda *_: None)
    yield
    data.pop(sr.STORE_KEY, None)


def test_linking_rules():
    now = 1_800_000_000
    ok, _ = sr.link_account(PLAYER, "tiktok", "@Kiwi.CS", now=now)
    assert ok and sr.linked_handle(PLAYER, "tiktok") == "kiwi.cs"
    ok, text = sr.link_account(OTHER, "tiktok", "kiwi.cs", now=now)
    assert not ok and "another member" in text
    ok, text = sr.link_account(PLAYER, "tiktok", "@newname", now=now + 3600)
    assert not ok and "recently" in text
    ok, _ = sr.link_account(PLAYER, "tiktok", "@newname", now=now + 8 * 86400)
    assert ok
    # The old name is free again.
    ok, _ = sr.link_account(OTHER, "tiktok", "kiwi.cs", now=now + 8 * 86400)
    assert ok


def test_claim_problems_in_order():
    parsed = sc.parse_post_url("https://www.tiktok.com/@kiwi/video/7300000000000000001")
    today = "2026-11-18"
    assert "Connect Discord" in sr.claim_problem(PLAYER, "", parsed, today)
    assert "isn't a link" in sr.claim_problem(PLAYER, STEAM, None, today)
    assert "Link your TikTok" in sr.claim_problem(PLAYER, STEAM, parsed, today)
    sr.link_account(PLAYER, "tiktok", "kiwi")
    assert sr.claim_problem(PLAYER, STEAM, parsed, today) == ""
    sr.store()["days"][str(PLAYER)] = today
    assert "already claimed today" in sr.claim_problem(PLAYER, STEAM, parsed, today)
    sr.store()["days"].clear()
    sr.store()["claims"][sc.post_ref("tiktok", "7300000000000000001")] = {"at": time.time()}
    assert "already been used" in sr.claim_problem(PLAYER, STEAM, parsed, today)
    sr.store()["strikes"][str(PLAYER)] = 3
    assert "can't claim" in sr.claim_problem(PLAYER, STEAM, parsed, today)


class FakeSupporterCog:
    def __init__(self, answer=None, error=None):
        self.calls = []
        self.answer = answer if answer is not None else {"ok": True, "expiresAt": 1900000000, "already": False}
        self.error = error

    async def call(self, method, *args):
        self.calls.append((method, args))
        if self.error:
            raise self.error
        return self.answer


@pytest.fixture
def wired(monkeypatch):
    """The cog with the host, the website and the post reader faked."""
    from cogs import supporter_roles
    host_calls = []
    state = {"host": (True, {"ok": True, "given": 5, "missing": 0, "cases": ["A", "B", "C", "D", "E"]}, ""),
             "post": {"title": "#ad ace #csgoproject", "author_unique_id": "kiwi"}}

    async def fake_host(method, path, payload=None):
        host_calls.append((path, payload))
        if path == "social-reward/take-back":
            return True, {"ok": True, "removed": 3}, ""
        return state["host"]

    async def fake_read(site, post_id, url):
        info = sc.PostInfo(site, post_id, url)
        if site == "tiktok" and state["post"] is not None:
            sc.apply_tiktok(info, state["post"])
        elif site == "tiktok":
            info.problem = "TikTok answered 404."
        else:
            info.problem = "Instagram doesn't let bots read posts."
        return info

    web = FakeSupporterCog()
    monkeypatch.setattr(sr.host_api, "call", fake_host)
    monkeypatch.setattr(sr.social_check, "read_post", fake_read)
    monkeypatch.setattr(supporter_roles, "_cog", web)
    monkeypatch.setattr(supporter_roles, "API_URL", "https://db.example")
    monkeypatch.setattr(supporter_roles, "API_TOKEN", "t")
    monkeypatch.setattr(supporter_roles, "request_refresh", lambda *_: None)
    bot = SimpleNamespace(guilds=[], get_user=lambda _id: None)
    cog = sr.SocialRewards(bot)
    sr.link_account(PLAYER, "tiktok", "kiwi")
    return SimpleNamespace(cog=cog, host_calls=host_calls, web=web, state=state)


def claim(cog, link, user=PLAYER):
    return asyncio.run(cog.process_claim(None, SimpleNamespace(id=user), link))


def test_a_good_claim_is_rewarded_once(wired):
    link = f"https://www.tiktok.com/@kiwi/video/{fresh_tiktok_id()}"
    text = claim(wired.cog, link)
    assert "5 cases" in text and "Supporter" in text
    path, payload = wired.host_calls[0]
    assert path == "social-reward"
    assert payload["steamId"] == STEAM and payload["ref"].startswith("social-tiktok-")
    assert wired.web.calls == [("grantSocialDay", (STEAM, payload["ref"]))]
    record = sr.store()["claims"][payload["ref"]]
    assert record["state"] == "rewarded" and record["web_state"] == "done"
    # The same day again, with a different post: refused before anything is asked.
    again = claim(wired.cog, f"https://www.tiktok.com/@kiwi/video/{fresh_tiktok_id(30)}")
    assert "already claimed today" in again
    assert len(wired.host_calls) == 1


def test_a_failed_check_uses_nothing_up(wired):
    wired.state["post"] = {"title": "ace #csgoproject", "author_unique_id": "kiwi"}
    text = claim(wired.cog, f"https://www.tiktok.com/@kiwi/video/{fresh_tiktok_id()}")
    assert "#ad" in text
    assert wired.host_calls == []
    assert sr.store()["claims"] == {} and sr.store()["days"] == {}


def test_host_trouble_uses_nothing_up(wired):
    wired.state["host"] = (False, {}, "Couldn't reach the host just now. Try again in a minute.")
    text = claim(wired.cog, f"https://www.tiktok.com/@kiwi/video/{fresh_tiktok_id()}")
    assert "Nothing was used up" in text
    assert sr.store()["claims"] == {} and sr.store()["days"] == {}


def test_website_trouble_is_retried_later(wired):
    from cogs import supporter_roles
    wired.web.error = supporter_roles.ApiError("the database API answered 503 (migration_needed)")
    text = claim(wired.cog, f"https://www.tiktok.com/@kiwi/video/{fresh_tiktok_id()}")
    assert "on its way" in text
    record = next(iter(sr.store()["claims"].values()))
    assert record["web_state"] == "retry"
    wired.web.error = None
    asyncio.run(wired.cog.retry_loop.coro(wired.cog))
    assert record["web_state"] == "done"


def test_old_instagram_posts_are_refused(wired):
    sr.link_account(PLAYER, "instagram", "kiwi")
    text = claim(wired.cog, "https://www.instagram.com/reel/DCaBcDeFgHi/")
    assert "more than 24 hours" in text


def test_unreadable_posts_go_to_staff(wired, monkeypatch):
    sent = []

    class Channel:
        async def send(self, text, view=None, embed=None, allowed_mentions=None):
            sent.append((text, embed))
            return SimpleNamespace(id=999)

    import cogs.feedback as feedback
    monkeypatch.setattr(feedback, "find_staff_channel", lambda guild: Channel())
    sr.link_account(PLAYER, "instagram", "kiwi")
    text = asyncio.run(wired.cog.process_claim(SimpleNamespace(), SimpleNamespace(id=PLAYER),
                                               f"https://www.instagram.com/reel/{fresh_ig_code()}/"))
    assert "staff will check" in text
    assert wired.host_calls == []
    ref, record = sr.claim_by_message(999)
    assert record["state"] == "pending"
    # Staff approve it: now it is rewarded.
    message = SimpleNamespace(id=999, content="claimed", edit=_async_none)
    outcome = asyncio.run(wired.cog.review_claim(SimpleNamespace(), message, SimpleNamespace(id=5, mention="@mod"),
                                                 True))
    assert "Approved" in outcome
    assert record["state"] == "rewarded" and record["checked"] == "staff"


def test_remove_takes_back_and_strikes(wired):
    claim(wired.cog, f"https://www.tiktok.com/@kiwi/video/{fresh_tiktok_id()}")
    ref, record = next(iter(sr.store()["claims"].items()))
    record["message_id"] = 4242
    message = SimpleNamespace(id=4242, content="posted", edit=_async_none)
    text = asyncio.run(wired.cog.remove_claim(None, message, SimpleNamespace(id=5, mention="@mod")))
    assert "3 of 5 cases taken back" in text
    assert "Strike 1 of 3" in text
    assert ("revokeSocialDay", (STEAM, ref)) in wired.web.calls
    assert record["state"] == "removed"
    assert "already removed" in asyncio.run(wired.cog.remove_claim(None, message, SimpleNamespace(id=5, mention="@m")))


async def _async_none(*args, **kwargs):
    return None


# ----------------------------------------------------------------------------
# The bot makes its own channels (19 Nov 2026)
# ----------------------------------------------------------------------------

class _Cat:
    def __init__(self, guild, cid, name):
        self.guild, self.id, self.name = guild, cid, name
        self.text_channels = []


class _Chan:
    _next = 900

    def __init__(self, guild, name, category=None):
        _Chan._next += 1
        self.guild, self.id, self.name = guild, _Chan._next, name
        self.category = category
        self.mention = f"#{name}"
        self.messages = {}
        if category is not None:
            category.text_channels.append(self)

    @property
    def category_id(self):
        return self.category.id if self.category is not None else None

    async def edit(self, category=None, reason=None):
        if self.category is not None:
            self.category.text_channels.remove(self)
        self.category = category
        category.text_channels.append(self)

    async def send(self, embed=None, view=None, **kw):
        _Chan._next += 1
        self.messages[_Chan._next] = embed
        return SimpleNamespace(id=_Chan._next)

    async def fetch_message(self, mid):
        if mid not in self.messages:
            import discord
            raise discord.NotFound(SimpleNamespace(status=404, reason="gone"), "gone")
        return self.messages[mid]

    def get_partial_message(self, mid):
        chan = self

        class _Partial:
            async def delete(self_inner):
                chan.messages.pop(mid, None)
        return _Partial()


class _Role:
    def __init__(self, rid):
        self.id = rid

    def __hash__(self):
        return self.id


class _Guild:
    def __init__(self):
        self.made = []
        self.channels = {}
        self.text_channels = []
        self.category = _Cat(self, sr.DEFAULT_CATEGORY_ID, "CONTENT")
        self.channels[self.category.id] = self.category
        self.default_role = _Role(1)
        self.me = _Role(2)

    def get_channel(self, cid):
        return self.channels.get(cid)

    def get_role(self, rid):
        return None

    def add(self, channel):
        self.channels[channel.id] = channel
        self.text_channels.append(channel)
        return channel

    async def create_text_channel(self, name, category=None, topic=None, overwrites=None, reason=None):
        self.made.append(name)
        return self.add(_Chan(self, name, category))


@pytest.fixture
def fake_channels(monkeypatch):
    import discord
    monkeypatch.setattr(discord, "CategoryChannel", _Cat)
    monkeypatch.setattr(discord, "TextChannel", _Chan)
    monkeypatch.setattr(sr, "save_data", lambda *_: None)
    monkeypatch.setattr(social_rules, "save_data", lambda *_: None)
    sr.store()["config"].clear()
    yield
    sr.store()["config"].clear()


def test_channels_are_made_in_the_content_category(fake_channels):
    guild = _Guild()
    cog = sr.SocialRewards(SimpleNamespace(guilds=[guild]))
    done = asyncio.run(cog.ensure_channels(guild))
    assert guild.made == ["claim-rewards", "community-posts"]
    config = sr.store()["config"]
    claim = guild.get_channel(config["claim_channel_id"])
    posts = guild.get_channel(config["posts_channel_id"])
    assert claim.name == "claim-rewards" and posts.name == "community-posts"
    assert claim.category is guild.category and posts.category is guild.category
    assert config["panel_message_id"] in claim.messages
    assert "posted the buttons in #claim-rewards" in done
    # A second start finds everything and does nothing.
    assert asyncio.run(cog.ensure_channels(guild)) == []
    assert guild.made == ["claim-rewards", "community-posts"]
    assert len(claim.messages) == 1


def test_existing_channels_are_used_and_moved_in(fake_channels):
    guild = _Guild()
    old = guild.add(_Chan(guild, "claim-rewards"))
    cog = sr.SocialRewards(SimpleNamespace(guilds=[guild]))
    done = asyncio.run(cog.ensure_channels(guild))
    assert guild.made == ["community-posts"]
    assert old.category is guild.category
    assert sr.store()["config"]["claim_channel_id"] == old.id
    assert any(d.startswith("moved #claim-rewards") for d in done)


def test_a_deleted_panel_is_posted_again(fake_channels):
    guild = _Guild()
    cog = sr.SocialRewards(SimpleNamespace(guilds=[guild]))
    asyncio.run(cog.ensure_channels(guild))
    claim = guild.get_channel(sr.store()["config"]["claim_channel_id"])
    claim.messages.clear()
    done = asyncio.run(cog.ensure_channels(guild))
    assert done == ["posted the buttons in #claim-rewards"]
    assert sr.store()["config"]["panel_message_id"] in claim.messages


# ----------------------------------------------------------------------------
# 21 Nov 2026: TikTok stopped telling bots the caption and who posted it
# ----------------------------------------------------------------------------

# What TikTok's oembed really sent back on 21 Nov 2026: only the player.
TIKTOK_PLAYER_ONLY = {
    "version": "1.0", "type": "video", "width": "325", "height": "578",
    "html": "<iframe src=\"https://www.tiktok.com/player/v1/7400000000000000123\"></iframe>",
    "provider_url": "https://www.tiktok.com", "provider_name": "TikTok",
    "embed_product_id": "7400000000000000123", "embed_type": "video",
}


def test_tiktok_player_only_answer_is_not_read():
    info = sc.PostInfo("tiktok", fresh_tiktok_id(), "u")
    sc.apply_tiktok(info, TIKTOK_PLAYER_ONLY)
    assert info.read is False
    assert "staff check it by eye" in info.problem


def test_empty_youtube_and_x_answers_are_not_read():
    yt = sc.PostInfo("youtube", "dQw4w9WgXcQ", "u")
    sc.apply_youtube(yt, {"type": "video"})
    assert yt.read is False
    x = sc.PostInfo("x", "1", "u")
    sc.apply_x(x, {"html": ""})
    assert x.read is False


def test_account_in_a_tiktok_link():
    assert sc.tiktok_link_account("https://www.tiktok.com/@someplayer/video/7400000000000000123?_r=1") == "someplayer"
    assert sc.tiktok_link_account("https://www.tiktok.com/@_/video/7400000000000000123") == ""
    assert sc.tiktok_link_account("https://www.tiktok.com/video/7400000000000000123") == ""


@pytest.fixture
def staff_channel(monkeypatch):
    sent = []

    class Channel:
        async def send(self, text, view=None, embed=None, allowed_mentions=None):
            sent.append((text, embed))
            return SimpleNamespace(id=4242)

    import cogs.feedback as feedback
    monkeypatch.setattr(feedback, "find_staff_channel", lambda guild: Channel())
    return sent


def staff_claim(cog, link):
    return asyncio.run(cog.process_claim(SimpleNamespace(), SimpleNamespace(id=PLAYER, name="kiwi"), link))


def test_tiktok_posts_it_cant_read_go_to_staff_not_caption_errors(wired, staff_channel):
    wired.state["post"] = TIKTOK_PLAYER_ONLY
    text = staff_claim(wired.cog, f"https://www.tiktok.com/@kiwi/video/{fresh_tiktok_id()}")
    assert "staff will check" in text
    assert "#ad" not in text and "didn't say who posted" not in text
    assert wired.host_calls == []
    ref, record = sr.claim_by_message(4242)
    assert record["state"] == "pending"
    embed = staff_channel[0][1]
    fields = {f.name: f.value for f in embed.fields}
    assert "from the link they pasted" in fields["Account in the link"]


def test_old_tiktok_posts_it_cant_read_are_still_refused(wired, staff_channel):
    wired.state["post"] = TIKTOK_PLAYER_ONLY
    text = staff_claim(wired.cog, f"https://www.tiktok.com/@kiwi/video/{fresh_tiktok_id(seconds_ago=31 * 3600)}")
    assert "more than 24 hours" in text
    assert staff_channel == [] and sr.store()["days"] == {}


def test_share_link_to_own_account_goes_to_staff_marked_checked(wired, staff_channel, monkeypatch):
    wired.state["post"] = TIKTOK_PLAYER_ONLY
    post_id = fresh_tiktok_id()

    async def follow(url):
        return f"https://www.tiktok.com/@kiwi/video/{post_id}?_r=1&_t=abc"

    monkeypatch.setattr(sr.social_check, "resolve_short_link", follow)
    text = staff_claim(wired.cog, "https://vm.tiktok.com/ZNabc1234/")
    assert "staff will check" in text
    fields = {f.name: f.value for f in staff_channel[0][1].fields}
    assert "TikTok's own link" in fields["Account in the link"]


def test_share_link_to_someone_elses_account_is_refused(wired, staff_channel, monkeypatch):
    wired.state["post"] = TIKTOK_PLAYER_ONLY

    async def follow(url):
        return f"https://www.tiktok.com/@someoneelse/video/{fresh_tiktok_id()}"

    monkeypatch.setattr(sr.social_check, "resolve_short_link", follow)
    text = staff_claim(wired.cog, "https://vm.tiktok.com/ZNabc1234/")
    assert "@someoneelse" in text and "@kiwi" in text
    assert staff_channel == [] and sr.store()["claims"] == {} and sr.store()["days"] == {}


def test_share_link_that_wont_open_says_so(wired, monkeypatch):
    async def follow(url):
        return ""

    monkeypatch.setattr(sr.social_check, "resolve_short_link", follow)
    text = staff_claim(wired.cog, "https://vm.tiktok.com/ZNabc1234/")
    assert "Couldn't open that TikTok share link" in text


def test_every_claim_result_is_logged(wired, monkeypatch):
    lines = []
    monkeypatch.setattr(sr.botlog, "decision", lambda area, text: lines.append((area, text)))
    wired.state["post"] = {"title": "ace #csgoproject", "author_unique_id": "kiwi"}
    claim(wired.cog, f"https://www.tiktok.com/@kiwi/video/{fresh_tiktok_id()}")
    assert lines and lines[-1][0] == "social"
    assert str(PLAYER) in lines[-1][1] and "#ad" in lines[-1][1] and "**" not in lines[-1][1]


# ---- 22 Nov 2026: a day of Supporter that gave up --------------------------

def test_old_database_api_is_explained_and_try_again_gives_the_day(wired, staff_channel):
    from cogs import supporter_roles
    wired.cog.bot.guilds = [SimpleNamespace()]
    wired.web.error = supporter_roles.ApiError("the database API answered 400 (not_allowed)")
    claim(wired.cog, f"https://www.tiktok.com/@kiwi/video/{fresh_tiktok_id()}")
    record = next(iter(sr.store()["claims"].values()))
    record["web_tries"] = sr.WEB_TRIES
    asyncio.run(wired.cog.retry_loop.coro(wired.cog))
    assert record["web_state"] == "failed"
    text, _embed = staff_channel[-1]
    assert "older copy" in text and "cs-db-api" in text
    assert record["fail_message_id"] == 4242

    edits = []

    async def edit(**kwargs):
        edits.append(kwargs)

    message = SimpleNamespace(id=4242, content=text, edit=edit)
    moderator = SimpleNamespace(id=1, mention="@mod")
    # Still broken: says why and leaves it failed.
    answer = asyncio.run(wired.cog.retry_day(None, message, moderator))
    assert answer.startswith("Still couldn't give it") and record["web_state"] == "failed"
    # Fixed: given, and the button goes.
    wired.web.error = None
    answer = asyncio.run(wired.cog.retry_day(None, message, moderator))
    assert answer.startswith("Given") and record["web_state"] == "done"
    assert edits and edits[-1]["view"] is None
    assert asyncio.run(wired.cog.retry_day(None, message, moderator)) == "The day of Supporter was already given."


def test_failed_days_from_the_last_week_are_tried_again_at_start():
    now = 1_800_000_000
    claims = sr.store()["claims"]
    claims["recent"] = {"state": "rewarded", "web_state": "failed", "web_tries": 30, "rewarded_at": now - 3600}
    claims["old"] = {"state": "rewarded", "web_state": "failed", "web_tries": 30, "rewarded_at": now - 10 * 86400}
    claims["removed"] = {"state": "removed", "web_state": "failed", "web_tries": 30, "rewarded_at": now - 3600}
    assert sr.retry_failed_days(now) == 1
    assert claims["recent"]["web_state"] == "retry" and claims["recent"]["web_tries"] == 0
    assert claims["old"]["web_state"] == "failed" and claims["removed"]["web_state"] == "failed"


def test_plain_problem_text():
    assert "older copy" in sr.plain_web_problem("the database API answered 400 (not_allowed)")
    assert "social_post_reward.sql" in sr.plain_web_problem("needs sql/migrations/social_post_reward.sql run")
    assert sr.plain_web_problem("could not reach it") == "could not reach it"
