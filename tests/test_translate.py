"""5 Dec 2026. Tests for auto translate: the offline "is this another
language?" guess and the DeepL calls (translate_text.py), then the Discord
side with a stand-in server (cogs/translate.py), plus a real discord.py load
of the automod group to check the new command builds and is bound."""
import asyncio, itertools, os, sys, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import aiohttp
import discord
from discord.ext import commands
import pytest

import storage
import translate_text as T
from cogs import automod as A
from cogs import translate as TR

_ids = itertools.count(700000)


def run(coro):
    return asyncio.run(coro)


def http_error(cls, status, text):
    return cls(types.SimpleNamespace(status=status, reason=text), text)


# ------------------------------------------------------------
# The offline guess
# ------------------------------------------------------------

OTHER_LANGUAGES = [
    "hola como estas amigo", "necesito ayuda con el launcher por favor", "vamos jugar", "que pasa",
    "oi mano bora jogar um jogo", "tem alguem ai pra jogar?", "quem quer jogar comigo",
    "ich bin müde und will nicht spielen", "was ist das für ein server", "wo seid ihr",
    "c'est pas mal du tout", "ciao ragazzi come state", "ik heb geen zin om te spelen",
    "co tam u was słychać", "ne yapıyorsun kanka", "selam beyler", "jag vill spela med er",
    "hej hur mår du", "nu am timp acum", "kde jste kluci",
    "привет, как дела?", "нужен один игрок", "да", "你好吗", "やばい", "한국 사람 있어요?", "مرحبا كيف حالك",
    "lol да",
]

ENGLISH_CHAT = [
    "gg wp", "lol", "ok", "no", "oh no", "anyone want to play wingman?", "this server is laggy af",
    "nt bro, unlucky", "ty for the help", "ez game ez life", "need 1 more for 5v5 pug",
    "who wants a 1v1 on aim map", "i can't join the lobby, it says error 5", "launcher won't open after the update",
    "that guy is toxic, kick him pls", "Ben is cheating on mirage", "what rank are you", "is the major on tonight",
    "i'm going to bed, gn all", "pre fire that corner next round", "the ai bots are too hard",
    "we won 16 to 3", "her aim is nuts", "an alt account", "to be fair it was a good game",
    # words other languages use too
    "die on site then", "i was so bad that game", "my mam said no", "cos i said so", "bin that off mate",
    "8pm est works for me", "he is on eu west, la la la", "van der Sar was a great keeper", "we need a medic lol",
    "Zoë and José are here", "sin city", "we will win", "do it on me",
    # map names, links, emoji, Discord tags, code
    "de_dust2 or de_inferno", "de dust or de inferno", "https://youtu.be/abc?que=el&la=los",
    "<:pepe:123456> <@1234567> <#7654321>", ":joy: :joy:", "```que el la los las```", "`hola como estas`",
    # text faces made from other alphabets
    "¯\\_(ツ)_/¯", "ಠ_ಠ", "(ノಠ益ಠ)ノ", "Σ(°Д°)", "(・ω・)",
    # too short to tell
    "que", "hola", "si", "", "😂😂😂", "   ",
]


@pytest.mark.parametrize("text", OTHER_LANGUAGES)
def test_guess_spots_other_languages(text):
    assert T.looks_foreign(text)


@pytest.mark.parametrize("text", ENGLISH_CHAT)
def test_guess_leaves_english_alone(text):
    assert not T.looks_foreign(text)


def test_fancy_letters_count_as_normal_letters():
    assert not T.looks_foreign("𝐰𝐡𝐨 𝐰𝐚𝐧𝐭𝐬 𝐭𝐨 𝐩𝐥𝐚𝐲")


def test_tidy_takes_out_what_is_not_language():
    assert T.tidy("hola <@123> mira https://x.com/a `code` <:pepe:1234> :smile: amigo") == "hola mira amigo"
    assert T.tidy("a ```long\ncode``` b") == "a b"
    assert len(T.tidy("я " * 5000)) <= T.MAX_SEND_CHARS


def test_same_meaning_ignores_case_and_punctuation():
    assert T.same_meaning("Hola!!", "hola")
    assert not T.same_meaning("hola", "hello")


def test_language_names():
    assert T.language_name("ES") == "Spanish"
    assert T.language_name("pt-br") == "Portuguese"
    assert T.language_name("XX") == "XX"


# ------------------------------------------------------------
# The DeepL calls
# ------------------------------------------------------------

class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status, self._payload, self._text = status, payload, text
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def json(self, content_type=None): return self._payload
    async def text(self): return self._text


class FakeSession:
    closed = False
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response, error, []
    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        if self.error: raise self.error
        return self.response
    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        if self.error: raise self.error
        return self.response


def test_deepl_is_asked_the_way_its_documentation_says():
    answer = {"translations": [{"detected_source_language": "ES", "text": "hello friend"}]}
    session = FakeSession(FakeResponse(200, answer))
    assert run(T.translate(session, "hola amigo", key="abc:fx")) == ("ES", "hello friend")
    method, url, kw = session.calls[0]
    assert (method, url) == ("POST", "https://api-free.deepl.com/v2/translate")
    assert kw["json"] == {"text": ["hola amigo"], "target_lang": "EN-GB"}
    assert kw["headers"]["Authorization"] == "DeepL-Auth-Key abc:fx"
    # A paid key (no ":fx" on the end) uses the other address.
    session = FakeSession(FakeResponse(200, answer))
    run(T.translate(session, "hola amigo", key="paidkey"))
    assert session.calls[0][1] == "https://api.deepl.com/v2/translate"


@pytest.mark.parametrize("status,error", [
    (403, T.BadKey), (456, T.QuotaOut), (429, T.Busy), (529, T.Busy), (500, T.Busy), (504, T.Busy),
    (400, T.TranslateError), (413, T.TranslateError),
])
def test_deepl_answers_that_are_not_a_translation(status, error):
    with pytest.raises(error):
        run(T.translate(FakeSession(FakeResponse(status, text="no")), "hola amigo", key="abc:fx"))


def test_deepl_unreachable_or_unreadable(monkeypatch):
    with pytest.raises(T.Busy):
        run(T.translate(FakeSession(error=aiohttp.ClientConnectionError("down")), "hola", key="k:fx"))
    with pytest.raises(T.Busy):
        run(T.translate(FakeSession(error=asyncio.TimeoutError()), "hola", key="k:fx"))
    with pytest.raises(T.TranslateError):
        run(T.translate(FakeSession(FakeResponse(200, {"oops": 1})), "hola", key="k:fx"))
    monkeypatch.delenv("DEEPL_API_KEY", raising=False)
    with pytest.raises(T.BadKey):
        run(T.translate(FakeSession(FakeResponse(200, {})), "hola"))


def test_usage():
    session = FakeSession(FakeResponse(200, {"character_count": 1234, "character_limit": 500000}))
    assert run(T.usage(session, key="k:fx")) == (1234, 500000)
    assert session.calls[0][:2] == ("GET", "https://api-free.deepl.com/v2/usage")
    assert run(T.usage(FakeSession(FakeResponse(403)), key="k:fx")) is None
    assert run(T.usage(FakeSession(error=aiohttp.ClientConnectionError("down")), key="k:fx")) is None


def test_a_real_request_over_http(monkeypatch):
    """The same calls with real aiohttp against a small web server on this
    machine that answers the way DeepL's documentation says DeepL does."""
    from aiohttp import web
    seen = {}

    async def translate_route(request):
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = await request.json()
        if seen["auth"] != "DeepL-Auth-Key good:fx":
            return web.Response(status=403, text="forbidden")
        return web.json_response({"translations": [{"detected_source_language": "RU", "text": "hi, how are you?"}]})

    async def usage_route(request):
        return web.json_response({"character_count": 42, "character_limit": 500000})

    async def go():
        app = web.Application()
        app.router.add_post("/v2/translate", translate_route)
        app.router.add_get("/v2/usage", usage_route)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        monkeypatch.setattr(T, "DEEPL_FREE", f"http://127.0.0.1:{port}")
        try:
            async with aiohttp.ClientSession() as session:
                assert await T.translate(session, "привет, как дела?", key="good:fx") == ("RU", "hi, how are you?")
                assert seen["body"] == {"text": ["привет, как дела?"], "target_lang": "EN-GB"}
                assert await T.usage(session, key="good:fx") == (42, 500000)
                with pytest.raises(T.BadKey):
                    await T.translate(session, "привет", key="wrong:fx")
        finally:
            await runner.cleanup()
    run(go())


# ------------------------------------------------------------
# The Discord side, with a stand-in server
# ------------------------------------------------------------

class Chan:
    def __init__(self, guild, name="general", category_id=None):
        self.guild, self.id, self.name, self.category_id = guild, next(_ids), name, category_id
        self.mention = f"<#{self.id}>"; self.sent = []; self.deleted_ids = []; self.can_send = True
    def permissions_for(self, member):
        return types.SimpleNamespace(send_messages=self.can_send, send_messages_in_threads=self.can_send)
    def get_partial_message(self, message_id):
        async def delete(): self.deleted_ids.append(message_id)
        return types.SimpleNamespace(delete=delete)


class Member:
    def __init__(self, guild, name="player", bot=False):
        self.id = next(_ids); self.guild = guild; self.name = name; self.display_name = name; self.bot = bot
        self.guild_permissions = discord.Permissions.none(); self.roles = []
    def __str__(self): return self.name


class Guild:
    def __init__(self):
        self.id = next(_ids); self.name = "CS:GO Project"; self.me = Member(self, "bot", bot=True)


class Msg:
    def __init__(self, channel, author, content):
        self.id = next(_ids); self.guild = channel.guild; self.channel = channel; self.author = author
        self.content = content; self.clean_content = content; self.webhook_id = None; self.gone = False
    async def reply(self, content=None, **kw):
        if self.gone:
            raise http_error(discord.NotFound, 404, "Unknown message")
        sent = types.SimpleNamespace(id=next(_ids), content=content, kw=kw)
        self.channel.sent.append(sent)
        return sent


class Deepl:
    """Stands in for translate_text.translate."""
    def __init__(self):
        self.asked = []; self.answer = ("ES", "hello, how are you my friend"); self.error = None
    async def __call__(self, session, text, key=None):
        self.asked.append(text)
        if self.error: raise self.error
        return self.answer


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("DEEPL_API_KEY", "testkey:fx")
    monkeypatch.delenv("TRANSLATE_MONTHLY_CHARS", raising=False)
    storage.data["translate"] = {}
    storage.data["automod"].update(enabled=False, banned_words=[], block_invites=False)
    storage.data["honeypot"].update(enabled=False, channel_id=None)
    monkeypatch.setattr(TR, "save_data", lambda d: None)
    deepl = Deepl()
    monkeypatch.setattr(T, "translate", deepl)
    guild = Guild()
    cog = TR.Translate(types.SimpleNamespace(loop=None))
    cog._http = lambda: None
    w = types.SimpleNamespace(guild=guild, cog=cog, deepl=deepl, chan=Chan(guild), player=Member(guild, "juan"))
    w.say = lambda text, chan=None, author=None: _say(w, text, chan, author)
    return w


def _say(w, text, chan=None, author=None):
    message = Msg(chan or w.chan, author or w.player, text)
    run(w.cog.on_message(message))
    return message


SPANISH = "hola como estas mi amigo"


def test_a_foreign_message_gets_an_english_reply_that_pings_nobody(world):
    world.say(SPANISH)
    assert world.deepl.asked == [SPANISH]
    reply = world.chan.sent[0]
    assert reply.content == "hello, how are you my friend\n-# Translated from Spanish"
    assert reply.kw["mention_author"] is False
    allowed = reply.kw["allowed_mentions"]
    assert (allowed.everyone, allowed.users, allowed.roles, allowed.replied_user) == (False, False, False, False)
    assert TR.tconf()["posted_total"] == 1
    assert TR.chars_this_month() == len(SPANISH)


def test_english_chat_is_never_sent_anywhere(world):
    for text in ("gg wp", "anyone want to play wingman?", "de_dust2 or de_inferno", "https://x.com/hola/como/estas"):
        world.say(text)
    assert world.deepl.asked == [] and world.chan.sent == []


def test_nothing_posted_when_deepl_says_it_was_english_or_gives_the_same_words_back(world):
    world.deepl.answer = ("EN", "hello how are you my friend")
    world.say(SPANISH)
    world.deepl.answer = ("ES", "Hola, como estas mi amigo hermano!")
    world.say(SPANISH + " hermano")
    world.deepl.answer = ("ES", "   ")
    world.say(SPANISH + " hermano bueno")
    assert len(world.deepl.asked) == 3 and world.chan.sent == []


def test_things_that_switch_it_off(world, monkeypatch):
    TR.tconf()["enabled"] = False
    world.say(SPANISH)
    TR.tconf()["enabled"] = True
    monkeypatch.delenv("DEEPL_API_KEY")
    world.say(SPANISH)
    monkeypatch.setenv("DEEPL_API_KEY", "testkey:fx")
    world.say(SPANISH, author=Member(world.guild, "otherbot", bot=True))
    world.say("!" + SPANISH)
    webhook = Msg(world.chan, world.player, SPANISH); webhook.webhook_id = 5
    run(world.cog.on_message(webhook))
    direct = Msg(world.chan, world.player, SPANISH); direct.guild = None
    run(world.cog.on_message(direct))
    muted = Chan(world.guild); muted.can_send = False
    world.say(SPANISH, chan=muted)
    assert world.deepl.asked == [] and world.chan.sent == []


def test_skipped_channels_categories_and_their_threads(world):
    skipped = Chan(world.guild, "espanol")
    in_category = Chan(world.guild, "other", category_id=4242)
    thread = types.SimpleNamespace(id=next(_ids), parent_id=skipped.id, guild=world.guild, name="thread")
    TR.tconf()["skip_channel_ids"] = [skipped.id, 4242]
    world.say(SPANISH, chan=skipped)
    world.say(SPANISH, chan=in_category)
    world.say(SPANISH, chan=thread)
    assert world.deepl.asked == []
    world.say(SPANISH)
    assert len(world.chan.sent) == 1


def test_the_trap_channel_is_left_alone(world):
    trap = Chan(world.guild, "do-not-type-here")
    storage.data["honeypot"].update(enabled=True, channel_id=trap.id)
    world.say(SPANISH, chan=trap)
    assert world.deepl.asked == []


def test_banned_words_never_come_out_through_a_translation(world):
    storage.data["automod"].update(enabled=True, banned_words=["badword"], block_invites=True)
    world.deepl.answer = ("ES", "you are a BadWord my friend")
    world.say(SPANISH)
    world.deepl.answer = ("ES", "join discord.gg/abcdef my friend")
    world.say(SPANISH + " hermano")
    assert len(world.deepl.asked) == 2 and world.chan.sent == []
    # A message auto-mod is about to delete is not even sent to DeepL.
    world.say(SPANISH + " badword")
    assert len(world.deepl.asked) == 2


def test_one_member_cannot_use_up_the_month(world):
    for number in range(TR.MEMBER_LIMIT + 3):
        world.say(f"{SPANISH} {'que ' * (number + 1)}")
    assert len(world.deepl.asked) == TR.MEMBER_LIMIT
    # Somebody else is still translated.
    world.say(SPANISH, author=Member(world.guild, "pedro"))
    assert len(world.deepl.asked) == TR.MEMBER_LIMIT + 1


def test_the_whole_server_has_a_limit_too(world):
    for number in range(TR.ALL_LIMIT + 5):
        world.say(f"{SPANISH} {'que ' * (number + 1)}", author=Member(world.guild, f"p{number}"))
    assert len(world.deepl.asked) == TR.ALL_LIMIT


def test_the_same_words_are_only_sent_to_deepl_once(world):
    world.say(SPANISH)
    world.say(SPANISH, author=Member(world.guild, "pedro"))
    assert len(world.deepl.asked) == 1 and len(world.chan.sent) == 2
    assert TR.chars_this_month() == len(SPANISH)


def test_deleting_the_original_deletes_the_translation(world):
    first = world.say(SPANISH)
    second = world.say(SPANISH + " hermano")
    reply_ids = [sent.id for sent in world.chan.sent]
    run(world.cog.on_raw_message_delete(types.SimpleNamespace(message_id=first.id)))
    assert world.chan.deleted_ids == [reply_ids[0]]
    run(world.cog.on_raw_bulk_message_delete(types.SimpleNamespace(message_ids={second.id, 999})))
    assert world.chan.deleted_ids == reply_ids
    # A second notice for the same message does nothing.
    run(world.cog.on_raw_message_delete(types.SimpleNamespace(message_id=first.id)))
    assert world.chan.deleted_ids == reply_ids


def test_original_deleted_before_the_translation_arrives(world):
    message = Msg(world.chan, world.player, SPANISH); message.gone = True
    run(world.cog.on_message(message))   # must not raise
    assert world.chan.sent == [] and TR.tconf()["posted_total"] == 0


def test_month_used_up_at_deepl_stops_the_asking(world):
    world.deepl.error = T.QuotaOut("used up")
    world.say(SPANISH)
    world.deepl.error = None
    world.say(SPANISH + " hermano")
    assert len(world.deepl.asked) == 1 and world.chan.sent == []
    assert TR.tconf()["quota_out_month"] == TR.this_month()
    # Next month it works again by itself.
    TR.tconf()["quota_out_month"] = "2020-01"
    world.say(SPANISH + " hermano")
    assert len(world.chan.sent) == 1


def test_busy_or_bad_key_pauses_instead_of_hammering(world):
    world.deepl.error = T.Busy("429")
    world.say(SPANISH)
    world.say(SPANISH + " hermano")
    assert len(world.deepl.asked) == 1
    world.cog._pause_until = 0
    world.deepl.error = T.BadKey("403")
    world.say(SPANISH + " bueno")
    world.say(SPANISH + " hermano bueno")
    assert len(world.deepl.asked) == 2 and world.chan.sent == []
    world.cog._pause_until = 0
    world.deepl.error = None
    world.say(SPANISH + " hermano")
    assert len(world.chan.sent) == 1


def test_the_bots_own_monthly_limit(world, monkeypatch):
    monkeypatch.setenv("TRANSLATE_MONTHLY_CHARS", "40")
    world.say(SPANISH)                      # 24 characters: fine
    world.say(SPANISH + " hermano")         # would pass 40: not sent
    assert len(world.deepl.asked) == 1 and len(world.chan.sent) == 1
    # A new month starts the count again.
    TR.tconf()["month"] = "2020-01"
    world.say(SPANISH + " hermano")
    assert len(world.deepl.asked) == 2
    assert TR.tconf()["month"] == TR.this_month()


def test_names_in_the_message_are_sent_as_names_not_ids(world):
    message = Msg(world.chan, world.player, "hola <@123456> como estas amigo")
    message.clean_content = "hola @Pedro como estas amigo"
    run(world.cog.on_message(message))
    assert world.deepl.asked == ["hola @Pedro como estas amigo"]


class Interaction:
    def __init__(self, guild):
        self.guild = guild; self.user = Member(guild, "staff"); self.sent = []
        outer = self
        class Response:
            async def defer(self, ephemeral=False): outer.deferred = ephemeral
        class Followup:
            async def send(self, text, ephemeral=False): outer.sent.append(text)
        self.response, self.followup = Response(), Followup()


def test_the_command(world, monkeypatch):
    async def fake_usage(session, key=None): return (1234, 500000)
    monkeypatch.setattr(T, "usage", fake_usage)
    command = world.cog.translate.callback
    i = Interaction(world.guild)
    run(command(world.cog, i))
    assert i.deferred is True
    assert "**Auto translate:** on" in i.sent[0] and "1,234 of 500,000" in i.sent[0]
    assert "Channels left alone:** none" in i.sent[0]

    i = Interaction(world.guild)
    run(command(world.cog, i, on=False, skip=world.chan))
    assert TR.tconf()["enabled"] is False and TR.tconf()["skip_channel_ids"] == [world.chan.id]
    assert "now **off**" in i.sent[0] and world.chan.mention in i.sent[0]
    world.say(SPANISH)
    assert world.deepl.asked == []

    i = Interaction(world.guild)
    run(command(world.cog, i, on=True, skip=world.chan))
    assert TR.tconf()["enabled"] is True and TR.tconf()["skip_channel_ids"] == []
    world.say(SPANISH)
    assert len(world.chan.sent) == 1

    monkeypatch.delenv("DEEPL_API_KEY")
    i = Interaction(world.guild)
    run(command(world.cog, i))
    assert "DEEPL_API_KEY" in i.sent[0] and "Not working yet" in i.sent[0]


def test_old_data_files_get_the_new_section():
    assert storage.DEFAULT_DATA["translate"]["enabled"] is True
    merged = storage._merge_defaults({"automod": {}}, storage.DEFAULT_DATA)
    assert merged["translate"]["skip_channel_ids"] == []


def test_command_builds_and_is_bound_to_its_own_cog():
    async def go():
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
        from shared import cs
        await A.setup_cog(bot)
        await TR.setup_cog(bot)
        payload = cs.to_dict(bot.tree)
        automod = next(o for o in payload["options"] if o["name"] == "automod")
        assert "translate" in {o["name"] for o in automod["options"]}
        assert len(automod["options"]) <= 25
        for o in automod["options"]:
            assert len(o["description"]) <= 100, o["name"]
        for command in A.automod_group.walk_commands():
            owner = command.callback.__qualname__.split(".")[0]
            if owner in ("AutoMod", "Translate"):
                assert type(command.binding).__name__ == owner, command.name
        await bot.close()
    asyncio.run(go())
