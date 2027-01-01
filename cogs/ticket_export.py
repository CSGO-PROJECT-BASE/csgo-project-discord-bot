"""
/cs ticket export (22 Dec 2026): one file of closed support tickets, with
names hidden, so the support team can count the most common problems.
NOT a cog: the command sits in cogs/tickets.py.

WHERE THE TICKETS COME FROM. Nothing new is stored. When a ticket closes, the
bot already posts to the ticket log channel (set with /cs setlogs):
  "Ticket Opened" (or "Crash Ticket Opened ...", "Account Unlock Ticket
      Opened", "Creator Code Request Opened")  ticket number, kind, who
  "Ticket Closed"        number, reason, rating if typed
  "Ticket Transcript #0042"  opened, closed, reason, rating, kind, problem
  "Transcript Part 1, 2..."  the messages, lines like **[18:02] name:** text,
                         cut every 4,000 letters (joined back before anything
                         is hidden, so nothing escapes across a cut)
  "Ticket Rated"         stars given later in a DM
Old transcripts without the newer fields still work. Text or HTML transcript
files attached to log messages (an older ticket bot) are used only when every
message in them is a "[time] name: text" line we understand; any other
layout is left out and counted, because names in it cannot be found.

HIDING (round 2 after review, 22 Dec 2026). Done before the file is made:
  * always: mentions, Discord ids, e-mail addresses, IP addresses, Steam ids
    and friend codes, profile links with or without https, Discord file
    links, and the user name in Windows and Linux paths;
  * the people in a ticket (who opened it, who wrote in it, who was
    mentioned, who closed it): every Discord, launcher and Steam name they
    are known by, anywhere in that ticket, also inside file names, with
    underscores, emoji, spaces or Turkish letters, and each word of a name
    with spaces unless it is an everyday word;
  * everybody else in the server: only where the text clearly means a
    person, that is names that look like a handle (digits, _ or .), names
    with spaces or emoji, and @name. A member called "driver" does not turn
    every "driver" in the file into a stand-in.
One person keeps one stand-in (Player 1, Staff 1, Bot) through one file. The
top of the file says hiding is not perfect (nicknames, first names), so the
file stays with staff. It only goes to the admin who asked, as a private
reply (or a DM when the private reply has run out), never to a channel and
never outside Discord.

SAFETY. Admins only. One export at a time for the whole bot, and each admin
can run one every 5 minutes after a finished one (a failed one does not
count). Reading stops at 50,000 log messages or 10 minutes; hiding stops when
13 minutes have gone in all. Either way the reply says the file is not
complete. One ticket that cannot be read is left out and counted, it never
stops the export. All matching is linear in the length of the text, and the
hiding runs in a thread, so the bot keeps answering.
"""
from __future__ import annotations

import asyncio
import html
import io
import json
import re
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import discord

import botlog
from storage import data, is_moderator

MAX_MESSAGES = 50_000              # log messages read at most per export
READ_LIMIT_SECONDS = 10 * 60       # stop reading after this
TOTAL_LIMIT_SECONDS = 13 * 60      # stop hiding after this; Discord's private reply lasts 15 minutes
REPLY_LIFETIME_SECONDS = 14 * 60   # past this, send by DM instead
COOLDOWN_SECONDS = 5 * 60          # per admin, after a finished export
OPEN_LOOKBACK_DAYS = 30            # read this far before the start for the "Ticket Opened" entries
RATING_LOOKAHEAD_DAYS = 14         # and this far after the end for ratings given later by DM
ATTACHMENT_MAX_BYTES = 2_000_000   # one old transcript file
ATTACHMENTS_TOTAL_BYTES = 50_000_000
MESSAGE_MAX_LETTERS = 20_000       # one message longer than this is cut
FILE_LIMIT_FALLBACK = 8_000_000    # Discord's smallest upload limit

TIME_LIMIT_SECONDS = READ_LIMIT_SECONDS  # older name, kept for callers

_running = asyncio.Lock()
_last_run: dict[int, float] = {}


# ------------------------------------------------------------
# What is read from the log channel
# ------------------------------------------------------------

@dataclass
class LogEntry:
    """One log channel message, cut down to plain data so the slow part can
    run in another thread without touching discord objects."""
    created_at: datetime
    embeds: list = field(default_factory=list)        # [{"title", "description", "fields": [(name, value)]}]
    files: list = field(default_factory=list)         # [(filename, text)]
    skipped_files: int = 0                            # old transcript files left out (too big, .json, failed)


def _utc(when):
    if when is None:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def entry_from_message(message) -> LogEntry:
    embeds = []
    for embed in getattr(message, "embeds", None) or []:
        embeds.append({
            "title": embed.title or "",
            "description": embed.description or "",
            "fields": [(f.name or "", f.value or "") for f in embed.fields],
        })
    return LogEntry(created_at=_utc(message.created_at), embeds=embeds)


_TRANSCRIPT_FILE = re.compile(r"(transcript|ticket)", re.IGNORECASE)
_TEXT_FILE = re.compile(r"\.(txt|html?|md|log)$", re.IGNORECASE)


def looks_like_transcript(attachment) -> bool:
    return bool(_TRANSCRIPT_FILE.search(getattr(attachment, "filename", "") or ""))


def is_transcript_file(attachment) -> bool:
    name = getattr(attachment, "filename", "") or ""
    return bool(_TRANSCRIPT_FILE.search(name) and _TEXT_FILE.search(name))


async def read_log(channel, after, before, *, max_messages=MAX_MESSAGES,
                   time_limit=READ_LIMIT_SECONDS, clock=time.monotonic):
    """Read the ticket log channel oldest first. Returns (entries, stopped)
    where stopped is None, "messages" or "time"."""
    entries: list[LogEntry] = []
    stopped = None
    began = clock()
    attachment_bytes = 0
    count = 0
    async for message in channel.history(limit=max_messages, after=after, before=before, oldest_first=True):
        count += 1
        entry = entry_from_message(message)
        for attachment in getattr(message, "attachments", None) or []:
            if not looks_like_transcript(attachment):
                continue
            size = getattr(attachment, "size", 0) or 0
            if (not is_transcript_file(attachment) or size > ATTACHMENT_MAX_BYTES
                    or attachment_bytes + size > ATTACHMENTS_TOTAL_BYTES):
                entry.skipped_files += 1      # .json, too big, or over the total: counted in the file
                continue
            try:
                raw = await attachment.read()
            except Exception as error:  # any failed download is counted, never stops the export
                botlog.swallowed("ticket export: reading an old transcript file", error)
                entry.skipped_files += 1
                continue
            attachment_bytes += len(raw)
            entry.files.append((attachment.filename, raw.decode("utf-8", errors="replace")))
        if entry.embeds or entry.files or entry.skipped_files:
            entries.append(entry)
        if count % 200 == 0:
            await asyncio.sleep(0)  # let the bot answer other things between pages
            if clock() - began > time_limit:
                stopped = "time"
                break
    if stopped is None and count >= max_messages:
        stopped = "messages"
    return entries, stopped


# ------------------------------------------------------------
# Who is who (taken on the main loop, used in the thread)
# ------------------------------------------------------------

@dataclass
class Person:
    names: list
    staff: bool = False
    bot: bool = False


def directory_from_guild(guild, players: dict | None = None) -> dict:
    """{user id: Person} for everyone in the server right now, plus the
    launcher (cs_name) and Steam names saved for linked players, also for
    players who have left the server."""
    people = {}
    for member in getattr(guild, "members", None) or []:
        names = {getattr(member, "name", None), getattr(member, "global_name", None),
                 getattr(member, "display_name", None), getattr(member, "nick", None), str(member)}
        try:
            staff = is_moderator(guild, member)
        except Exception as error:  # a half-loaded member must not stop the export
            botlog.swallowed("ticket export: checking a member's staff role", error)
            staff = False
        people[member.id] = Person(sorted(n for n in names if isinstance(n, str) and n),
                                   staff=staff, bot=bool(getattr(member, "bot", False)))
    add_saved_names(people, players if players is not None else data.get("players") or {})
    return people


def add_saved_names(people: dict, players: dict) -> None:
    for key, record in (players or {}).items():
        if not str(key).isdigit() or not isinstance(record, dict):
            continue
        extra = [record.get(n) for n in ("cs_name", "steam_name", "discord_username")]
        extra = [n for n in extra if isinstance(n, str) and n.strip()]
        if not extra:
            continue
        person = people.setdefault(int(key), Person([]))
        person.names = sorted(set(person.names) | set(extra))


# ------------------------------------------------------------
# Hiding
# ------------------------------------------------------------

# Everyday words. A name that is one of these is never hidden inside
# sentences (it still is on author lines and in mentions), or every "driver"
# in the file would turn into a stand-in and spoil the counting.
# 22 Dec 2026 review: map, gun, hardware, launcher and game words, so a member
# called Mirage or Nvidia does not hide what the problem was.
COMMON_WORDS = set("""
about after again also always anyone anything around back because been before being best better black blue
bought cannot case cases change chat check client close code could crash crashed crashes dead death delete
discord does doing done download error every everyone fine first fixed force friend friends game games ghost
going good great have help hello here inventory just keep knife know launcher like little load loading login
lost love major make many match matches maybe mode money more much need never night nothing open other over
people play player players please really report reset right same server servers should since skin skins
something still stuck support sure team thank thanks that their them then there these they thing think this
time today trade update very want wanted what when where which while white with without work working would
your hacker cheater cheat cheats steam valve legend shadow sniper killer gamer staff ticket tickets bans
driver drivers windows mouse sound screen monitor map maps file files folder log logs user users admin
the and for you can not but all any new old big small one two three red green pro king queen boss god
great the can not was are has his her its our out now how who why yes off top low high fast slow
cool nice bad sad mad fire ice dark light night day star moon sun wolf fox cat dog bear lion tiger
above accept access account accounts actually added adding address advice against agent allow allowed
almost alone along already alright although amazing angel another answer answered anyway apply appeal april
asked asking audio august autumn avatar avoid awake aware badge banned basic battle beach beast become began
begin behind believe below beside between beyond blade blank blind block blocked blood board bonus books
boost bottom brain brand brave bread break bring broke broken brother brown buddy buggy build built bunny
burger butter button buying cable calling camera cannot captain cards career carry catch cause center chain
chair champ channel chaos charge cheap checked cherry chicken chief child choice choose chosen cinema claim
class clean clear click clicked climb clock closed cloud clutch coach coffee color colour combat comes coming
common config connect connected connection console contact content control controller copied corner count
couple course cover covered crack crate crazy create created credit crown crystal cursed custom daily damage
dance danger dated dealer dealt debug december decide delay deleted demon demos desert design desktop detail
detect device diamond didnt digital dinner direct dirty disable display doctor doesnt dollar dollars double
dragon drawn dream dress drink drive driving dropped drops early earth eight either elite email empty enable
ended enemy energy engine enjoy enough enter entire entry equal errors event events exact example except
exist exists exited expect expert extra fails failed failing faith false family famous farmer father fault
favor february fewer field fifth fight figure final finally flash flight floor flower focus follow forest
forget forgot format forum found fourth frame france frank freeze freezes fresh friday front frozen fruit
funny garden general german getting giant given giving glass global gloves golden goods grand graphics grass
group growth guard guess guest guide gunner hacked hacks handle happen happened happy harbor hardware heart
heavy helped helper hidden history holder honest honey horse hotel hours house however human hunter ignore
image impact inside install installed instead internet invite issue issues items jacket january joined judge
juice july jumped junior keyboard kicked killed kills knight known label large later launch launched laptop
laser layer leader learn least leave legal lemon level levels limit limited liquid listen lives local locked
longer looked looking loser lower lucky lunch magic maker march marker master matter means medal medium member
menu merry message metal method middle might minor minute minutes mirror mission missing mobile model modern
moment monday monkey monster month morning mother motion moved movie music myself native nature needed
network newer ninja noble noise normal north noted notice novel number ocean october offer office often
online opened opening option orange order ought owner paint panel paper parent party passed password patch
pause payment peace penny period person phone photo piece pilot pistol pixel place plain plane planet plant
plastic plate played playing plenty pocket point poison police popup power press price pride prime print
prize probably problem problems profile program proper proud prove public purple quick quiet radio raised
random range ranked ranks rapid rated rather reach ready realm reason rebel recent record refund region
reload remove removed repair repeat reply restart result return review rifle river robot rocket rogue round
router royal ruler rules safety saint salty sanity saturday saved saving scale scared scene school score
scout script season second secret select sending sense serious served service setting settings seven shade
shake shape share sharp shell shield shift shoot shooter short shotgun shown sides sight signal silent silver
simple single sister sixth skill skills sleep slice slide smart smile smoke snake solid solve sorry space
speak special speed spell spent spider spirit sport spray spring squad stage stand start started state
status steel stick sticker stock stone stopped store storm story strange street strike strong student study
stuff style sugar summer sunday super sweet switch sword system table taken talking teacher teams tears
tested texas theme things third thought throw thunder thursday timer tired title token tonight total touch
tower track traded trader train trash trust truth tuesday turbo twice under unless until updated upper urban
usual valid value vapor video viewer village virus vision visit voice waiting warning watch water weapon
weather wednesday weird whale wheel whole window winner winter within woman women wonder wooden world worry
worth write wrong young yours youth zombie continued counter offensive global
mirage inferno nuke overpass ancient anubis vertigo dust dust2 cobblestone cache train tuscan office agency italy
karambit bayonet butterfly kukri falchion bowie talon navaja stiletto ursus skeleton paracord survival
deagle glock tec9 awper scout galil famas negev mag7 nova xm1014 bizon ump45 mac10 molotov grenade flashbang decoy
nvidia radeon geforce intel ryzen vulkan directx opengl bluetooth logitech razer steelseries discord twitch chrome
firefox onedrive avast defender norton malwarebytes kaspersky firewall antivirus amd gpu cpu ram ssd hdd windows
launcher installer update patreon trade armoury armory casual competitive wingman deathmatch retake premier faceit
matchmaking lobby queue crosshair viewmodel resolution stretched fullscreen windowed borderless refresh stutter
stuttering lagging hitreg tickrate latency packet jitter ping choke inventory sticker souvenir stattrak doppler fade
asiimov gungnir howl dragonlore charm graffiti pattern float wear verification verify hours banned unban appeal
cheating wallhack aimbot spinbot triggerbot smurf smurfing toxic griefing teamkill afk overlay reinstall reinstalled
reboot restarted unplug headset microphone volume keybind keybinds autobuy buymenu bindings jumpthrow bunnyhop
validate corrupted corrupt extract folder missing library redistributable runtime admin administrator permission
permissions certificate account bomb defuse defuser plant planted terrorist terrorists spectate spectator coach
rejoin reconnect disconnected timeout timeouts kick kicked surrender overtime halftime warmup freezetime
currently sometimes usually basically literally honestly tomorrow yesterday immediately completely properly
already perfect different suddenly randomly fastcup esplay leetify steam
""".split())

_TURKISH = {0x130: "i", 0x131: "i"}  # İ and ı: lower() would make İ two letters long


def fold(text: str) -> str:
    """Lower case that keeps every letter in its place (Turkish İ ı I i all
    become i), so a match found in the folded text is the same span in the
    real text."""
    folded = text.translate(_TURKISH).lower()
    if len(folded) != len(text):  # never seen, but never let the spans slip
        folded = "".join(c if len(c.lower()) != 1 else c.lower() for c in text.translate(_TURKISH))
    return folded


_MENTION = re.compile(r"<@!?(\d{5,22})>")
_ROLE = re.compile(r"<@&\d+>")
_CHANNEL = re.compile(r"<#\d+>")
_MARKDOWN_ESCAPE = re.compile(r"\\([_*~|`>\\])")
_DISCORD_FILE = re.compile(r"(?:https?://)?(?:cdn|media)\.discordapp\.(?:com|net)/\S+", re.IGNORECASE)
_PROFILE_LINK = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:[\w-]+\.)*(?:steamcommunity\.com|s\.team|steamid\.(?:io|uk|xyz|pro)|faceit\.com|"
    r"csstats\.gg|leetify\.com|cstracker\.gg|csst\.at|scope\.gg|esplay\.com|fastcup\.net|twitch\.tv|"
    r"youtube\.com|youtu\.be|tiktok\.com|twitter\.com|x\.com|instagram\.com|facebook\.com|fb\.com|kick\.com|"
    r"reddit\.com/u(?:ser)?|discord(?:app)?\.com/(?:users|invite)|discord\.gg|paypal\.me|paypal\.com|"
    r"ko-fi\.com|patreon\.com|github\.com|linktr\.ee|snapchat\.com|throne\.com|streamlabs\.com)"
    r"(?:(?:/|%2[Ff])\S*)?", re.IGNORECASE)
_STEAM_ID = re.compile(r"(?<!\d)7656119\d{10}(?!\d)|(?<!\d)7656(?:[ .-]?\d){13}(?!\d)|STEAM_[0-5]:[01]:\d+|"
                       r"\[?U:1:\d+\]?", re.IGNORECASE)
_FRIEND_CODE = re.compile(r"(?<![\w-])(?=[A-Z0-9-]{10}(?![\w-]))(?=[0-9-]*[A-Z])[A-Z0-9]{5}-[A-Z0-9]{4}(?![\w-])")
_EMAIL_DOMAIN = re.compile(r"@ ?[\w-]+(?:\.[\w-]+)*")
_EMAIL_EXTRA = set("._+-%'")
_IPV4 = re.compile(
    r"(?<!\d)(?<!\d\.)((?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3})"
    r"(?::\d{1,5})?(?!\d)(?!\.\d)")
_IPV6 = re.compile(
    r"(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}(?![\w:])"
    r"|(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){1,6}:(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,5})?(?![\w:])")
_LONG_NUMBER = re.compile(r"(?<!\d)\d{15,22}(?!\d)")
_SEP = r"(?:[\\/]|%5[Cc]|%2[Ff])"
# The user folder name: up to the next separator (spaces, brackets and
# apostrophes allowed) or, with nothing after it, the rest of the line up to
# a comma or bracket. Separators are counted, never repeated without limit,
# so a long run of slashes stays fast.
_USER_PATH = re.compile(
    r"(?<![\w])((?:[A-Za-z]:)?" + _SEP + r"{0,3}(?:Users|Documents and Settings|home)" + _SEP + r"{1,3})"
    r"([^\\/\r\n\"<>|%:]{1,80}?(?=" + _SEP + r")|[^\\/\r\n\"<>|%:,;()]{1,80})", re.IGNORECASE)
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u2060\ufeff]")
_AT_NAME = re.compile(r"(?<![\w@])@(?!everyone\b|here\b|someone\b|role\b|Player \d|Staff \d|Bot\b)[^\s@]{2,32}")
_WORD = re.compile(r"\w+")
_HANDLE = re.compile(r"\w+(?:[.\-]\w+)*")
_STAND_IN = re.compile(r"(?:Player|Staff) \d+|Bot")


def _hide_emails(text: str) -> str:
    """name@place.com -> [e-mail]. Done by hand from each @ so a long run of
    letters cannot make it slow."""
    out = []
    last = 0
    for match in _EMAIL_DOMAIN.finditer(text):
        domain = match.group(0)
        start = match.start()
        left = start
        spaced = left >= 2 and text[left - 1] == " " and (text[left - 2].isalnum() or text[left - 2] in _EMAIL_EXTRA)
        if spaced or domain.startswith("@ "):
            # "john.smith @ gmail.com": only with a real domain, or "ask @ 5" would go
            if "." not in domain:
                continue
            if spaced:
                left -= 1
        # name@anything with no space is always hidden: a cut e-mail
        # ("john.smith@g") or a handle, both private.
        word_end = left
        while left > last and (text[left - 1].isalnum() or text[left - 1] in _EMAIL_EXTRA):
            left -= 1
        if left == word_end:
            continue
        if text[max(0, left - 7):left].lower() == "mailto:":
            left -= 7
        out.append(text[last:left])
        out.append("[e-mail]")
        last = match.end()
    out.append(text[last:])
    return "".join(out)


_GAME_VERSION = re.compile(r"1\.3\d\.\d{1,2}\.\d{1,2}")


def _hide_ipv4(match) -> str:
    # Only the game's own version (1.38.8.1) is kept; 1.x is a real home
    # address in many countries, so everything else is hidden.
    whole = match.group(0)
    return whole if _GAME_VERSION.fullmatch(whole) else "[IP address]"


def _core(name: str) -> str:
    """A folded name without the symbols, dots and emoji at its ends."""
    folded = fold(name.strip())
    start, end = 0, len(folded)
    while start < end and not folded[start].isalnum():
        start += 1
    while end > start and not folded[end - 1].isalnum():
        end -= 1
    return folded[start:end]


def _ticket_variants(name: str) -> set:
    """Every way a ticket person's name is hidden in their own ticket."""
    out = set()
    full = fold(name.strip())
    bare = full.split("#")[0] if re.search(r"#\d{4}$", full) else full
    for one in (full, bare, _core(full), _core(bare)):
        if len(one) >= 2 and one not in COMMON_WORDS:
            out.add(one)
    for word in _WORD.findall(_core(bare)):
        if len(word) >= 3 and word not in COMMON_WORDS and not word.isdigit():
            out.add(word)
    for word in re.split(r"[_.\-]+", _core(bare)):
        if len(word) >= 4 and word not in COMMON_WORDS and not word.isdigit():
            out.add(word)
    squashed = re.sub(r"[\s_.\-]+", "", _core(bare))
    if len(squashed) >= 4 and squashed not in COMMON_WORDS:
        out.add(squashed)                       # "frostbyte77" for frostbyte_77
    return out


class Hider:
    """Gives each person one stand-in for the whole file and hides personal
    details in any text."""

    def __init__(self, people: dict, bot_id: int | None = None):
        self.people = people or {}
        self.bot_id = bot_id
        self.labels: dict = {}          # person key -> stand-in
        self.counts = {"Player": 0, "Staff": 0}
        self.by_name: dict = {}         # folded name -> user id (anyone the bot knows)
        self.aliases: dict = {}         # folded name -> person key (players matched by their place in a ticket)
        self.handles: dict = {}         # folded handle-like name -> key, for people outside the ticket
        self.multi: dict = {}           # folded name with spaces or symbols -> key
        self.multi_first: dict = {}     # its first word -> {(where that word starts in it, its length)}
        for user_id, person in self.people.items():
            if person.bot or user_id == bot_id:
                continue      # "CS:GO Project" in a sentence or a folder stays as it is
            for name in person.names:
                self._index(name, ("id", user_id))

    # Remembers a name that has to be hidden, in every way it may be written.
    def _index(self, name, key):
        full = fold(name.strip())
        if not full:
            return
        if key[0] == "id":
            self.by_name.setdefault(full, key[1])
            core = _core(full)
            if core:
                self.by_name.setdefault(core, key[1])
        core = _core(full)
        if not core:
            return
        if " " in core or core != full and not re.fullmatch(r"[\w.#]+", full):
            # names with spaces or symbols (emoji): unmistakably a person.
            # The whole name with its symbols is always hidden; the name
            # without them only when it is not made of everyday words.
            words = _WORD.findall(core)
            texts = {full} if full != core and len(full) >= 3 else set()
            if len(core) >= 4 and any(w not in COMMON_WORDS for w in words) and " " in core:
                texts |= {core, full}
            if texts:
                for text in texts:
                    first = _WORD.search(text)
                    if first:
                        self.multi.setdefault(text, key)
                        self.multi_first.setdefault(first.group(0), set()).add((first.start(), len(text)))
        elif core not in COMMON_WORDS and (
                len(core) >= 5 or len(core) >= 3 and (
                    re.search(r"[\d_.]", core) or not core.isascii() or re.search(r"[a-z][A-Z]", name))):
            # any name of 5 or more letters that is not an everyday word, and
            # shorter ones that look like a handle (digits, _ or ., another
            # alphabet, CamelCase)
            self.handles.setdefault(core, key)
            squashed = re.sub(r"[_.\-]+", "", core)
            if squashed != core and len(squashed) >= 5 and squashed not in COMMON_WORDS:
                self.handles.setdefault(squashed, key)

    def remember_writer(self, name, key) -> None:
        """A name somebody wrote under is hidden all through the file, not
        only in their own ticket, unless it is an everyday word."""
        core = _core(name)
        for one in (core, core.split("#")[0]):
            if len(one) >= 3 and one not in COMMON_WORDS:
                self.handles.setdefault(one, key)

    # --- stand-ins ---------------------------------------------------

    def key_for(self, user_id=None, name=None):
        if user_id is not None:
            return ("id", int(user_id))
        folded = fold((name or "?").strip())
        if folded in self.aliases:
            return self.aliases[folded]
        for one in (folded, folded.split("#")[0], _core(folded)):
            if one in self.by_name:
                return ("id", self.by_name[one])
        return ("name", folded)

    def label_key(self, key) -> str:
        if key in self.labels:
            return self.labels[key]
        person = self.people.get(key[1]) if key[0] == "id" else None
        if (person and person.bot) or (key[0] == "id" and key[1] == self.bot_id):
            text = "Bot"
        else:
            # Unknown people (renamed, or left the server) are players: a
            # departed staff member shown as a player is the smaller harm.
            kind = "Staff" if person and person.staff else "Player"
            self.counts[kind] += 1
            text = f"{kind} {self.counts[kind]}"
        self.labels[key] = text
        return text

    def label(self, user_id=None, name=None) -> str:
        return self.label_key(self.key_for(user_id, name))

    def names_of(self, key) -> list:
        names = list(self.people[key[1]].names) if key[0] == "id" and key[1] in self.people else []
        if key[0] == "name":
            names.append(key[1])
        names += [alias for alias, target in self.aliases.items() if target == key]
        return names

    def add_alias(self, name, key) -> None:
        self.aliases[fold(name.strip())] = key

    # --- hiding ------------------------------------------------------

    def ticket_pattern(self, keys):
        """A pattern for the names of the people in one ticket, or None."""
        variants = {}
        for key in keys:
            for name in self.names_of(key):
                for one in _ticket_variants(name):
                    variants.setdefault(one, key)
        if not variants:
            return None, {}
        alternatives = "|".join(re.escape(v) for v in sorted(variants, key=len, reverse=True))
        return re.compile(r"(?<![^\W_])(?:" + alternatives + r")(?![^\W_])"), variants

    # Finds where a name stands in a text.
    def _spans(self, folded, pattern, variants):
        spans = []
        if pattern is not None:
            for match in pattern.finditer(folded):
                spans.append((match.start(), match.end(), variants[match.group(0)]))
        if self.handles:
            for match in _HANDLE.finditer(folded):
                token = match.group(0)
                seps = [i for i, c in enumerate(token) if c in "._-"]
                starts = [0] + [i + 1 for i in seps]
                ends = seps + [len(token)]
                if len(seps) > 12:          # a very long token: whole, start and end pieces only
                    starts, ends = [0, starts[-1]], [ends[0], len(token)]
                for begin in starts:
                    for finish in sorted((e for e in ends if e > begin), reverse=True):
                        key = self.handles.get(token[begin:finish])
                        if key is not None:
                            spans.append((match.start() + begin, match.start() + finish, key))
                            break
        if self.multi_first:
            for match in _WORD.finditer(folded):
                places = self.multi_first.get(match.group(0))
                if not places:
                    continue
                for offset, length in places:
                    start = match.start() - offset
                    if start < 0:
                        continue
                    piece = folded[start:start + length]
                    key = self.multi.get(piece)
                    if key is None:
                        continue
                    before = folded[start - 1] if start else " "
                    after = folded[start + length] if start + length < len(folded) else " "
                    if not before.isalnum() and not after.isalnum():
                        spans.append((start, start + length, key))
        return spans

    # Takes names, ids and links out of a text, so an export holds no private
    # things.
    def hide(self, text: str, pattern=None, variants=None) -> str:
        if not text:
            return ""
        if len(text) > MESSAGE_MAX_LETTERS:
            text = text[:MESSAGE_MAX_LETTERS] + " [cut]"
        text = _INVISIBLE.sub("", text).replace("\uff20", "@")
        text = _MARKDOWN_ESCAPE.sub(r"\1", text)
        text = _MENTION.sub(lambda m: self.label(user_id=int(m.group(1))), text)
        text = _ROLE.sub("@role", text)
        text = _CHANNEL.sub("#channel", text)
        text = _DISCORD_FILE.sub("[Discord file]", text)
        text = _hide_emails(text)
        text = _PROFILE_LINK.sub("[profile link]", text)
        text = _STEAM_ID.sub("[Steam ID]", text)
        text = _FRIEND_CODE.sub("[friend code]", text)
        text = _IPV6.sub("[IP address]", text)
        text = _IPV4.sub(_hide_ipv4, text)
        text = _LONG_NUMBER.sub("[ID]", text)
        text = _USER_PATH.sub(lambda m: m.group(1) + "[user]", text)

        # Names: found in the folded text, swapped in the real text.
        folded = fold(text)
        spans = self._spans(folded, pattern, variants or {})
        if spans:
            spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
            out, last = [], 0
            for start, end, key in spans:
                if start < last:
                    continue
                if _STAND_IN.fullmatch(text[start:end]):
                    continue
                out.append(text[last:start])
                out.append(self.label_key(key))
                last = end
            out.append(text[last:])
            text = "".join(out)
        return _AT_NAME.sub("@someone", text)


# ------------------------------------------------------------
# Putting tickets back together
# ------------------------------------------------------------

_NUMBER = re.compile(r"#?(\d{1,7})")
_LINE = re.compile(r"^\*\*\[(\d{1,2}:\d{2})\] (.+?):\*\* ?(.*)$")
_OLD_LINE = re.compile(r"^\[([^\]]{1,40})\]\s*([^:\n\[\]]{1,64}?):\s?(.*)$")
_STARS = re.compile(r"([1-5]) out of 5")


def _parse_time(text, fallback=None):
    text = (text or "").strip()
    for pattern in ("%Y-%m-%d %H:%M UTC", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        return _utc(datetime.fromisoformat(text))
    except ValueError:
        return fallback


def _number(text):
    found = _NUMBER.search(text or "")
    return int(found.group(1)) if found else None


def _mention_id(text):
    found = _MENTION.search(text or "")
    return int(found.group(1)) if found else None


def _stars(text):
    found = _STARS.search(text or "")
    if found:
        return int(found.group(1))
    count = (text or "").count("★")
    return count if 1 <= count <= 5 else None


def _kind_from_title(title):
    title = title.lower()
    if "crash" in title:
        return "Crash ticket (from the launcher)"
    if "unlock" in title:
        return "Account unlock"
    if "creator" in title:
        return "Creator code request"
    if "appeal" in title:
        return "Ban appeal"
    return None


def _is_open_entry(low):
    return low.endswith("opened") or "opened (" in low


def _new_ticket(number):
    return {"number": number, "kind": None, "opened": None, "closed": None, "reason": None, "rating": None,
            "problem": None, "opened_by": None, "closed_by": None, "parts": [], "has_transcript": False,
            "old_file": False}


def _old_file_text(filename, text):
    """The text of an older bot's transcript file, or None when its layout is
    not one we understand (names in it could not be found)."""
    if filename.lower().endswith((".html", ".htm")):
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
        text = re.sub(r"<br\s*/?>|</(p|div|li|tr|h\d)>", "\n", text, flags=re.I)
        text = html.unescape(re.sub(r"<[^>]+>", "", text))
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or not all(_OLD_LINE.match(line) for line in lines):
        return None
    return "\n".join(lines)


def rebuild_tickets(entries):
    """Turn log entries (oldest first) back into one record per closed
    ticket. Tickets still open, or with only an opening entry, are left out.
    Returns (tickets, old files left out)."""
    tickets = []
    latest = {}       # number -> the newest record with that number
    last_header = None
    skipped_files = 0

    def record(number, *, fresh=False):
        current = latest.get(number)
        if current is None or fresh:
            current = _new_ticket(number)
            tickets.append(current)
            latest[number] = current
        return current

    for entry in entries:
        for embed in entry.embeds:
            title = embed["title"].strip()
            fields = {name.strip().lower(): value for name, value in embed["fields"]}
            low = title.lower()

            if low.startswith("ticket transcript"):
                number = _number(title)
                if number is None:
                    continue
                current = latest.get(number)
                stale = current is None or current["has_transcript"] or (
                    current["closed"] is not None and entry.created_at - current["closed"] > timedelta(hours=1))
                ticket = record(number, fresh=stale)
                ticket["has_transcript"] = True
                ticket["closed"] = _parse_time(fields.get("closed"), entry.created_at)
                ticket["opened"] = _parse_time(fields.get("opened"), ticket["opened"])
                ticket["reason"] = fields.get("reason") or ticket["reason"]
                ticket["rating"] = _stars(fields.get("support rating")) or ticket["rating"]
                ticket["kind"] = fields.get("kind of problem") or fields.get("kind") or ticket["kind"]
                ticket["problem"] = fields.get("the problem") or ticket["problem"]
                ticket["opened_by"] = _mention_id(fields.get("opened by")) or ticket["opened_by"]
                ticket["closed_by"] = _mention_id(fields.get("closed by")) or ticket["closed_by"]
                last_header = ticket

            elif low.startswith("transcript part"):
                if last_header is not None:
                    last_header["parts"].append(embed["description"])

            elif low == "ticket closed":
                number = _number(fields.get("ticket"))
                if number is None:
                    continue
                current = latest.get(number)
                ticket = record(number, fresh=current is None or current["closed"] is not None)
                ticket["closed"] = entry.created_at
                ticket["reason"] = fields.get("reason") or ticket["reason"]
                ticket["rating"] = _stars(fields.get("support rating")) or ticket["rating"]
                ticket["closed_by"] = _mention_id(fields.get("closed by")) or ticket["closed_by"]

            elif low == "ticket rated":
                number = _number(fields.get("ticket"))
                if number is not None and number in latest:
                    latest[number]["rating"] = _stars(fields.get("support rating")) or latest[number]["rating"]

            elif _is_open_entry(low):
                number = _number(fields.get("ticket"))
                if number is None:
                    continue
                ticket = record(number, fresh=True)
                ticket["opened"] = entry.created_at
                ticket["opened_by"] = _mention_id(fields.get("opened by"))
                ticket["kind"] = (fields.get("kind of problem") or fields.get("kind")
                                  or _kind_from_title(title) or "Support")
                ticket["problem"] = fields.get("the problem")

        for filename, text in entry.files:
            text = _old_file_text(filename, text)
            if text is None:
                skipped_files += 1
                continue
            ticket = _new_ticket(_number(filename))
            ticket["closed"] = entry.created_at
            ticket["has_transcript"] = True
            ticket["old_file"] = True
            ticket["kind"] = "Older transcript file"
            ticket["parts"].append(text)
            tickets.append(ticket)

    return [t for t in tickets if t["closed"] is not None], skipped_files


PART_SIZE = 4000                   # ticket_close.py cuts the transcript every 4,000 letters
_LINE_START = re.compile(r"\*\*\[\d{1,2}:\d{2}\]")
_MID_LINE = re.compile(r"(?<=\S)[ \t]*(?=\*\*\[\d{1,2}:\d{2}\] [^*\n]{1,64}?:\*\*)")


def join_parts(parts):
    """Put the transcript back together. Discord trims spaces and line
    breaks at both ends of every part, so:
      * a part shorter than 4,000 letters that is not the last lost
        something at its end: a break goes back (a line break when the next
        part starts a message line, otherwise a space);
      * a full part may still have lost a line break at the start of the
        next one, so a next part that starts a message line gets one back;
      * a "**[17:02] name:**" glued into the middle of a line starts a new one."""
    whole = ""
    for index, part in enumerate(parts):
        part = part or ""
        if index and whole and part:
            if _LINE_START.match(part):
                whole += "\n"
            elif len(parts[index - 1] or "") < PART_SIZE:
                whole += " "
        whole += part
    return _MID_LINE.sub("\n", whole)


def _messages(ticket):
    """The transcript as [time, author name, text]. The parts are joined
    first: Discord's 4,000 letter cut can fall in the middle of anything."""
    out = []
    whole = "".join(ticket["parts"]) if ticket.get("old_file") else join_parts(ticket["parts"])
    line_pattern = _OLD_LINE if ticket.get("old_file") else _LINE
    for line in whole.splitlines():
        found = line_pattern.match(line)
        if found:
            out.append([found.group(1), found.group(2).strip(), found.group(3)])
        elif out:
            out[-1][2] += "\n" + line
        elif line.strip():
            out.append(["", "", line])
    return out


# ------------------------------------------------------------
# Making the file
# ------------------------------------------------------------

def _prepare(ticket, hider, people, bot_names):
    """Who is who in one ticket. Returns (opener stand-in, closer stand-in,
    messages with authors swapped, the people of this ticket)."""
    opener = ticket["opened_by"]
    keys = []
    opener_key = hider.key_for(user_id=opener) if opener else None
    if opener_key:
        keys.append(opener_key)
    closer_key = hider.key_for(user_id=ticket["closed_by"]) if ticket["closed_by"] else None
    messages = _messages(ticket)
    authors = []
    for message in messages:
        name = message[1]
        if not name:
            continue
        if fold(name) in bot_names:
            message[1] = ("bot",)
            continue
        authors.append((message, name, hider.key_for(name=name)))
    # Renamed, or left the server: when nobody writing is the opener, the
    # first person nobody knows is taken to be them.
    if opener_key and not any(key == opener_key for _, _, key in authors):
        for index, (message, name, key) in enumerate(authors):
            if key[0] == "name":
                hider.add_alias(name, opener_key)
                for j, (m2, n2, _k2) in enumerate(authors):
                    if fold(n2) == fold(name):
                        authors[j] = (m2, n2, opener_key)
                break
    for message, name, key in authors:
        message[1] = key
        keys.append(key)
        hider.remember_writer(name, key)
    text = " ".join([ticket["reason"] or "", ticket["problem"] or "", ticket["kind"] or ""] + [m[2] for m in messages])
    for found in _MENTION.finditer(text):
        keys.append(("id", int(found.group(1))))
    if closer_key:
        keys.append(closer_key)
    # Stand-ins in the order people appear, so the first player is Player 1.
    for key in keys:
        hider.label_key(key)
    return opener_key, closer_key, messages, list(dict.fromkeys(keys))


def make_export(entries, people, *, start=None, end=None, bot_id=None, made_at=None, bot_names=(),
                deadline=None, clock=time.monotonic, read_stopped=None):
    """The finished file as text, the tickets and a short summary. Pure: no
    discord, so it can run in a thread. deadline is a clock() time after which
    it stops and says the file is not complete."""
    made_at = made_at or datetime.now(timezone.utc)
    tickets, skipped_files = rebuild_tickets(entries)
    skipped_files += sum(getattr(e, "skipped_files", 0) for e in entries)
    if start:
        tickets = [t for t in tickets if t["closed"] >= start]
    if end:
        tickets = [t for t in tickets if t["closed"] < end]
    tickets.sort(key=lambda t: (t["closed"], t["number"] or 0))

    hider = Hider(people, bot_id=bot_id)
    bot_names = {fold(n) for n in bot_names if n}
    skipped_tickets = 0
    stopped = False

    prepared = []
    for ticket in tickets:
        if deadline is not None and clock() > deadline:
            stopped = True
            break
        try:
            prepared.append((ticket, _prepare(ticket, hider, people, bot_names)))
        except Exception as error:  # one odd ticket never stops the export
            botlog.swallowed(f"ticket export: ticket #{ticket.get('number')} left out", error)
            skipped_tickets += 1

    out_tickets = []
    for ticket, (opener_key, closer_key, messages, keys) in prepared:
        if deadline is not None and clock() > deadline:
            stopped = True
            break
        try:
            pattern, variants = hider.ticket_pattern(keys)

            def hide(text):
                return hider.hide(text, pattern, variants)

            def who(author):
                if author == ("bot",):
                    return "Bot"
                return hider.label_key(author) if isinstance(author, tuple) else ""

            out_tickets.append({
                "number": ticket["number"],
                "type": hide(ticket["kind"] or "Support"),
                "opened": ticket["opened"].strftime("%Y-%m-%d %H:%M UTC") if ticket["opened"] else None,
                "closed": ticket["closed"].strftime("%Y-%m-%d %H:%M UTC"),
                "close_reason": hide(ticket["reason"] or ""),
                "rating": ticket["rating"],
                "problem": hide(ticket["problem"] or ""),
                "opened_by": hider.label_key(opener_key) if opener_key else None,
                "closed_by": hider.label_key(closer_key) if closer_key else None,
                "transcript_found": ticket["has_transcript"],
                "messages": [{"time": t, "from": who(a), "text": hide(text)} for t, a, text in messages],
            })
        except Exception as error:  # one odd ticket never stops the export
            botlog.swallowed(f"ticket export: ticket #{ticket.get('number')} left out", error)
            skipped_tickets += 1

    rated = [t["rating"] for t in out_tickets if t["rating"]]
    by_type = {}
    for t in out_tickets:
        by_type[t["type"]] = by_type.get(t["type"], 0) + 1
    summary = {
        "tickets": len(out_tickets),
        "rated": len(rated),
        "average_rating": round(sum(rated) / len(rated), 2) if rated else None,
        "by_type": dict(sorted(by_type.items(), key=lambda kv: -kv[1])),
        "skipped_tickets": skipped_tickets,
        "skipped_files": skipped_files,
        "stopped": stopped,
        "read_stopped": read_stopped,
    }
    return render_text(out_tickets, summary, start, end, made_at), out_tickets, summary


# Writes the tickets as one text file.
def render_text(tickets, summary, start, end, made_at):
    def day(when, default):
        return when.strftime("%Y-%m-%d") if when else default
    last_day = (end - timedelta(days=1)) if end else None
    lines = [
        "CS:GO Project support tickets",
        f"Made {made_at.strftime('%Y-%m-%d %H:%M UTC')}. Tickets closed from {day(start, 'the first log')} "
        f"to {day(last_day, 'now')}.",
        "HIDING IS NOT PERFECT. Names, ids, e-mail and IP addresses, Steam ids and profile links are swapped for",
        "stand-ins such as Player 1 and Staff 1, but a nickname, a first name or a misspelt name can still be in",
        "the text. Keep this file with staff. Never post it in a public channel or send it outside the team.",
        "",
        f"Tickets: {summary['tickets']}",
        f"Rated: {summary['rated']}" + (f", average {summary['average_rating']} out of 5"
                                         if summary["average_rating"] is not None else ""),
    ]
    if summary.get("skipped_tickets"):
        lines.append(f"Left out: {summary['skipped_tickets']} tickets that could not be read.")
    if summary.get("skipped_files"):
        lines.append(f"Left out: {summary['skipped_files']} old transcript files (a layout this cannot read "
                     "safely, too big, .json, or the download failed).")
    if summary.get("read_stopped") == "time":
        lines.append("NOT COMPLETE: reading the log stopped after 10 minutes. Pick a shorter range of days.")
    elif summary.get("read_stopped") == "messages":
        lines.append(f"NOT COMPLETE: reading the log stopped at {MAX_MESSAGES:,} messages. "
                     "Pick a shorter range of days.")
    if summary.get("stopped"):
        lines.append("NOT COMPLETE: hiding names ran out of time. Pick a shorter range of days for the rest.")
    lines.append("By type:")
    lines += [f"  {kind}: {count}" for kind, count in summary["by_type"].items()] or ["  none"]
    for t in tickets:
        lines += [
            "",
            "=" * 60,
            f"Ticket #{t['number']:04d}" if t["number"] is not None else "Ticket (number not known)",
            f"Type: {t['type']}",
            f"Opened: {t['opened'] or 'not known'}",
            f"Closed: {t['closed']}",
            f"Close reason: {t['close_reason'] or 'not given'}",
            f"Rating: {str(t['rating']) + ' out of 5' if t['rating'] else 'none'}",
        ]
        if t["problem"]:
            lines.append(f"The problem: {t['problem']}")
        lines.append(f"Opened by: {t['opened_by'] or 'not known'}. Closed by: {t['closed_by'] or 'not known'}.")
        lines.append("-" * 60)
        if not t["transcript_found"]:
            lines.append("(No transcript was saved for this ticket.)")
        for m in t["messages"]:
            stamp = f"[{m['time']}] " if m["time"] else ""
            who = f"{m['from']}: " if m["from"] else ""
            lines.append(f"{stamp}{who}{m['text']}")
    return "\n".join(lines) + "\n"


def pack(text, tickets, summary, base_name, limit):
    """(bytes, filename). Plain text when it is small; otherwise a zip with
    the text and a JSON copy for tools, which shrinks it a lot."""
    raw = text.encode("utf-8")
    if len(raw) <= limit // 2:
        return raw, base_name + ".txt"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr(base_name + ".txt", raw)
        zipped.writestr(base_name + ".json", json.dumps({"summary": summary, "tickets": tickets}, indent=1))
    return buffer.getvalue(), base_name + ".zip"


# ------------------------------------------------------------
# The command
# ------------------------------------------------------------

def parse_day(text):
    """A day typed by the admin. Takes 2026-12-01 or 01/12/2026."""
    text = (text or "").strip()
    if not text:
        return None
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ValueError(text)


def _why(error) -> str:
    """Discord's own reason, for the log: status, code and words."""
    status = getattr(error, "status", None)
    code = getattr(error, "code", None)
    text = getattr(error, "text", None) or str(error)
    return " ".join(str(x) for x in (status, f"code {code}" if code else None, text) if x)


async def _deliver(interaction, user, began, text, body=None, filename=None, clock=time.monotonic):
    """The private reply, or a DM when Discord's private reply has run out.
    Returns True when it reached the admin."""
    def file():
        return discord.File(io.BytesIO(body), filename=filename) if body is not None else None
    if clock() - began < REPLY_LIFETIME_SECONDS:
        try:
            if body is None:
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.followup.send(text, file=file(), ephemeral=True)
            return True
        except discord.HTTPException as error:
            botlog.swallowed(f"ticket export: the private reply was refused ({_why(error)}), trying a DM", error)
    try:
        note = "Your ticket export could not be sent as a private reply, so here it is by DM. "
        if body is None:
            await user.send(note + text)
        else:
            await user.send(note + text, file=file())
        return True
    except (discord.HTTPException, AttributeError) as error:
        botlog.problem(f"ticket export: the DM to the admin was refused too ({_why(error)})", error)
        return False


# Command: gives an admin the closed tickets of a time span as a file.
async def export_command(interaction: discord.Interaction, start: str | None, end: str | None,
                         clock=time.monotonic) -> None:
    guild = interaction.guild
    user = interaction.user
    perms = getattr(user, "guild_permissions", None)
    if guild is None or not (perms and perms.administrator):
        await interaction.response.send_message("Only admins can export tickets.", ephemeral=True)
        return
    try:
        start_day = parse_day(start)
        end_day = parse_day(end)
    except ValueError as error:
        await interaction.response.send_message(
            f"I couldn't read the day \"{str(error)[:40]}\". Type it like 2026-12-01.", ephemeral=True)
        return
    end_cut = end_day + timedelta(days=1) if end_day else None
    if start_day and end_cut and start_day >= end_cut:
        await interaction.response.send_message("The start day must be before the end day.", ephemeral=True)
        return
    log_channel = guild.get_channel(data["config"].get("ticket_log_channel_id") or 0)
    if log_channel is None:
        await interaction.response.send_message(
            "No ticket log channel is set, so there is nothing to export. Run `/cs setlogs` first.", ephemeral=True)
        return
    last = _last_run.get(user.id)
    if last is not None and clock() - last < COOLDOWN_SECONDS:
        minutes = int((COOLDOWN_SECONDS - (clock() - last)) // 60) + 1
        await interaction.response.send_message(
            f"You made an export a moment ago. Try again in {minutes} minute{'s' if minutes != 1 else ''}.",
            ephemeral=True)
        return
    if _running.locked():
        await interaction.response.send_message(
            "Another export is being made right now. Try again in a few minutes.", ephemeral=True)
        return

    async with _running:
        began = clock()
        await interaction.response.defer(ephemeral=True, thinking=True)
        after = start_day - timedelta(days=OPEN_LOOKBACK_DAYS) if start_day else None
        before = end_cut + timedelta(days=RATING_LOOKAHEAD_DAYS) if end_cut else None
        try:
            entries, stopped = await read_log(log_channel, after, before, clock=clock)
            people = directory_from_guild(guild)
            me = getattr(guild, "me", None)
            bot_names = [getattr(me, "name", None), getattr(me, "display_name", None), str(me) if me else None]
            text, tickets, summary = await asyncio.to_thread(
                make_export, entries, people, start=start_day, end=end_cut,
                bot_id=getattr(me, "id", None), bot_names=bot_names,
                deadline=began + TOTAL_LIMIT_SECONDS, clock=clock, read_stopped=stopped)
            name = "tickets " + (start_day.strftime("%Y-%m-%d") if start_day else "start") + " to " + \
                (end_day or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
            limit = getattr(guild, "filesize_limit", None) or FILE_LIMIT_FALLBACK
            body, filename = await asyncio.to_thread(pack, text, tickets, summary, name, limit)
        except discord.Forbidden:
            await _deliver(interaction, user, began,
                           f"I can't read {log_channel.mention}. Give me Read Message History there.", clock=clock)
            return
        except Exception as error:
            botlog.problem("ticket export failed", error)
            await _deliver(interaction, user, began, "The export failed. The bot log has the reason.", clock=clock)
            return

        if len(body) > limit:
            await _deliver(interaction, user, began,
                           f"{summary['tickets']} tickets is too big for one Discord file. "
                           "Pick a shorter range of days.", clock=clock)
            return
        notes = []
        if stopped == "time":
            notes.append("Reading stopped after 10 minutes, so this is not every ticket: pick a shorter range.")
        elif stopped == "messages":
            notes.append(f"Reading stopped at {MAX_MESSAGES:,} log messages, so this is not every ticket: "
                         "pick a shorter range.")
        if summary["stopped"]:
            notes.append("Hiding names ran out of time, so this is not every ticket: pick a shorter range.")
        if summary["skipped_tickets"] or summary["skipped_files"]:
            notes.append(f"Left out: {summary['skipped_tickets']} tickets and {summary['skipped_files']} old "
                         "files that could not be read safely.")
        average = f", average rating {summary['average_rating']} out of 5" if summary["average_rating"] else ""
        delivered = await _deliver(
            interaction, user, began,
            f"{summary['tickets']} closed tickets{average}. Names are hidden, but not perfectly: keep this file "
            f"with staff. " + " ".join(notes), body, filename, clock=clock)
        if delivered:
            _last_run[user.id] = clock()   # only a finished export starts the wait
        botlog.decision(
            "tickets", f"{botlog.who(user)} exported {summary['tickets']} tickets "
                       f"({start or 'start'} to {end or 'now'})"
                       + (f", not complete ({stopped or 'hiding time'})" if stopped or summary["stopped"] else "")
                       + ("" if delivered else ", but it could not be sent to them"))
