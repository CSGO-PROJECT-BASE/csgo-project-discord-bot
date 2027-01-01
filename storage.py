"""
Central JSON-backed storage for the CS:GO Project bot.

Every cog imports `data` from here and calls `save_data()` after mutating
it. Keeping this in one module (instead of each cog managing its own file)
means every part of the bot always sees the same state.
"""
import asyncio
import atexit
import json
import os
import threading

import botlog

DATA_FILE = "data.json"

MODERATOR_ROLE_ID = int(os.getenv("MODERATOR_ROLE_ID") or 100000000000000001)  # put your own ID in .env
# Used by cogs/roster_api.py to build the website's Team page - everyone
# currently holding this role shows up under "Owner" there, live, without
# needing a manually maintained list of Discord IDs anywhere.
OWNER_ROLE_ID = int(os.getenv("OWNER_ROLE_ID") or 100000000000000002)  # put your own ID in .env

DEFAULT_DATA = {
    "ticket_count": 0,
    "open_tickets": {},
    "config": {
        "category_id": None,
        "staff_role_id": MODERATOR_ROLE_ID,
        "emoji": "🎫",
        "panel_message_id": None,
        # Extra ticket categories the bot made because Discord allows only 50
        # channels in one category (cogs/tickets.py).
        "overflow_category_ids": [],
        "audit_log_channel_id": None,
        "moderation_log_channel_id": None,
        "ticket_log_channel_id": None,
    },
    "warnings": {
        # "user_id": [ {"reason": str, "moderator_id": int, "timestamp": iso str}, ... ]
    },
    "giveaways": {
        # "message_id": {
        #   "prize": str, "channel_id": int, "guild_id": int, "host_id": int,
        #   "winners": int, "end_time": iso str, "entrants": [ids],
        #   "ended": bool
        # }
    },
    "automod": {
        "enabled": False,
        "banned_words": [],
        "block_invites": False,
        "mention_spam_limit": 5,
        "spam_enabled": False,
        "spam_message_threshold": 5,
        "spam_interval_seconds": 5,
        "exempt_role_ids": [],
        # How long a spam mute lasts, and the mutes running now (each with
        # the time it ends), so they end by themselves even after a restart.
        "spam_mute_minutes": 30,
        "spam_mutes": [],
        "old_spam_mutes_found": False,
    },
    "welcome": {
        "enabled": False,
        "channel_id": None,
        "join_message": "Welcome {mention} to **{server}**! You're member #{count}.",
        "leave_channel_id": None,
        "leave_enabled": False,
        "leave_message": "**{user}** has left the server. We're now at {count} members.",
    },
    "players": {
        # "user_id": { "steam_id": str or None, "steam_name": str or None,
        #              "cs_name": str or None }
        #
        # cs_name is their CS:GO PROJECT username - the name the game shows
        # above their head - which is not the same thing as their Steam persona
        # and is the one a server nickname should match. It arrives from the
        # launcher when they link (see cogs/discord_link.py) and is preferred
        # over steam_name everywhere a nickname is set.
        #
        # This maps a Discord user to their SteamID64 for the bot's own use
        # (/cs link). All actual stats — skill rating, rank tier, placement
        # progress — are fetched live from the VPS Elo API (see cogs/profiles.py),
        # NOT stored here.
    },
    "verification": {
        # Join verification (cogs/verification.py). Channels and roles are set
        # with /cs verify setup; the requirements with /cs verify settings.
        "config": {
            "panel_channel_id": None,
            "panel_message_id": None,
            "review_channel_id": None,
            "log_channel_id": None,
            "verified_role_id": None,
            "awaiting_role_id": None,
            "reviewer_role_id": None,
            "premier_min": 7500,
            "faceit_min_level": 4,
            "fastcup_min": 750,         # 13 Dec 2026: FastCup CS2 5v5 rating
            "esplay_min": 1,            # 14 Dec 2026: Esplay rating, 1 = any rating
            "min_hours": 100,
            "trust_review_at": 75.0,
            "review_unknown_trust": False,
            "reapply_hours": 24,
        },
        # "user_id": { "status": "checking|approved|review|denied|fix",
        #              "steam_id", "steam_name", "answers", "submitted_at",
        #              "decided_at", "decided_by", "reasons", "passed",
        #              "evidence", "review_message_id", "reapply_after" }
        "records": {},
        # review message id (str) -> applicant's Discord id (str)
        "review_messages": {},
    },
    "supporter_roles": {
        # Donator/Supporter roles from website payments (cogs/supporter_roles.py).
        # Set with /cs roles setup; until then roles named "Supporter" and
        # "Supporter+" are used if they exist. The key names below are the
        # website's old words: donator = Supporter, supporter = Supporter+.
        "donator_role_id": None,
        "supporter_role_id": None,
        # None = the donations channel (DEFAULT_THANKS_CHANNEL_ID in the cog).
        "thanks_channel_id": None,
        "welcome_dm": True,
        # Discord id (str) -> "donator" | "supporter": roles the BOT gave, the
        # only ones it will ever take away.
        "granted": {},
        # Discord ids (str) already sent the thank-you DM.
        "welcomed": [],
    },
    "creators": {
        # Content creator channel and creator code requests (cogs/creators.py).
        "config": {
            "channel_id": None,
            "panel_message_id": None,
            # True once the bot has made the channel by itself, so a channel
            # deleted on purpose is not made again on every restart.
            "auto_made": False,
        },
        # Discord id (str) -> {"creator": bool, "wants_code": bool or None,
        #   "link": str, "platform": str (the first place they listed),
        #   "links": [{"link": str, "platform": str}, ...] (every place),
        #   "wanted_code": str,
        #   "ticket_number": int, "answered_at": float, "requested_at": float}
        "answers": {},
    },
    "honeypot": {
        # The trap channel for hacked accounts (cogs/honeypot.py, 12 Oct 2026).
        # Anyone who posts in it is kicked (or banned) and their recent
        # messages deleted. Set with /cs automod honeypot.
        "enabled": False,
        "channel_id": None,
        "warning_message_id": None,
        # "kick" = ban and lift it straight away, so they can rejoin.
        # "ban" = they stay banned.
        "action": "kick",
        # How many hours of their messages are deleted (1 to 168).
        "delete_hours": 1,
        # True once the bot has made the channel by itself, so a channel
        # deleted on purpose is not made again on every restart.
        "auto_made": False,
        "caught_total": 0,
        # The last 25 caught: {"user_id", "name", "at", "action", "result"}.
        "recent": [],
        # Kick-mode bans that could not be lifted at once, tried every minute:
        # {"guild_id", "user_id", "tries"}.
        "pending_unbans": [],
    },
    "crossban": {
        # CrossBan, the ban list shared with other servers (cogs/crossban.py,
        # 17 Oct 2026). Changed with /cs crossban settings.
        "share_bans": True,          # add every ban made here to CrossBan
        "check_on_join": True,       # look up everyone who joins
        "alert_channel_id": None,    # None = verification review channel, else moderation log
        "verify_action": "review",   # applicant on CrossBan: "review" or "deny"
        # Discord ID (str) -> {"at", "name", "reason", "steam_ids", "result"}:
        # bans we added, so an unban here takes ours off again.
        "shared": {},
        # Adds and removals CrossBan could not take yet, tried every 10 minutes:
        # {"action", "guild_id", "user_id", "name", "reason", "moderator_id",
        #  "steam_ids", "tries", "since", "last_error"}
        "unsent": [],
        "last_sweep": {},
    },
    "translate": {
        # Auto translate (cogs/translate.py, 5 Dec 2026): messages in another
        # language get an English translation posted under them. Changed with
        # /cs automod translate.
        "enabled": True,
        # Channels (or whole categories) the bot leaves alone.
        "skip_channel_ids": [],
        # Characters sent to DeepL in the month named in "month" (YYYY-MM).
        "month": "",
        "chars_this_month": 0,
        # The month in which DeepL said the characters were used up.
        "quota_out_month": "",
        "posted_total": 0,
    },
    # NOTE: matchmaking (queue/matches) and Elo storage were removed from the
    # bot — matchmaking runs in the CS:GO Project app and stats live on the
    # VPS Elo API. Those sections are intentionally no longer part of the schema.
}


def _merge_defaults(target, defaults):
    """Recursively fill in any keys missing from an older data.json."""
    for key, value in defaults.items():
        if key not in target:
            target[key] = value
        elif isinstance(value, dict) and isinstance(target[key], dict):
            _merge_defaults(target[key], value)
    return target


def load_data():
    if not os.path.exists(DATA_FILE):
        with open(DATA_FILE, "w") as f:
            json.dump(DEFAULT_DATA, f, indent=2)
    with open(DATA_FILE, "r") as f:
        loaded = json.load(f)
    return _merge_defaults(loaded, DEFAULT_DATA)


_save_lock = threading.Lock()

# SAVING WITHOUT MAKING ANYONE WAIT (28 Sep 2026).
# save_data() used to lay out and write the whole of data.json on the bot's
# only thread, every time anything changed. Nothing else (no button, no reply)
# could happen while it did, and the file only grows: every verification keeps
# its full report. Inside the running bot a save now:
#   1. waits SAVE_DELAY_SECONDS, so a burst of changes (a crowd pressing Enter
#      on a giveaway, the saves one verification makes) is written once;
#   2. takes a snapshot of the data in compact form on the bot's thread (fast,
#      and nothing can change under it);
#   3. lays it out with the usual indentation and writes it on a worker
#      thread, through the same temporary-file-and-swap as before.
# Every change is still written, the file looks exactly as before, and the
# delay is short on purpose because it is also the most a crash could lose.
# Anything still waiting is written when the bot shuts down.
SAVE_DELAY_SECONDS = 0.25
# After a failed write (a full disk, say), how long before trying again.
SAVE_RETRY_SECONDS = 5.0

_pending = {
    "data": None,       # the dict to save (always storage.data in the bot)
    "dirty": False,     # changed since the last snapshot was taken
    "loop": None,       # the event loop the timer and writer belong to
    "timer": None,      # the scheduled snapshot, if one is waiting
    "writing": False,   # a worker thread is writing a snapshot right now
    "generation": 0,    # bumped on every save_data() call
    "written": -1,      # generation of the newest snapshot on disk
}


def _write_text(text: str, generation=None) -> None:
    """Write data.json safely.

    The file is written to a temporary file next to it and then swapped in
    with one rename, so a crash, a restart by the host panel or a full disk in
    the middle of a save can never leave a half-written data.json behind (a
    half-written one stops the bot from starting at all). The lock keeps two
    saves from ever writing the temporary file at the same time, and an older
    snapshot never replaces a newer one.
    """
    temp_file = DATA_FILE + ".tmp"
    with _save_lock:
        if generation is not None:
            if generation <= _pending["written"]:
                return
            _pending["written"] = generation
        with open(temp_file, "w") as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        try:
            os.replace(temp_file, DATA_FILE)
        except OSError:
            # Some Windows setups refuse the swap while another program has
            # data.json open. Fall back to the old direct write rather than
            # lose the save.
            with open(DATA_FILE, "w") as f:
                f.write(text)


def _write_snapshot(snapshot: str, generation: int) -> None:
    """Worker thread: lay the compact snapshot out as usual and write it.
    Parsing and re-printing gives exactly what json.dumps(data, indent=2)
    gave, without touching the live data from this thread."""
    _write_text(json.dumps(json.loads(snapshot), indent=2), generation)


def save_data(data):
    """Save data.json. Call it after changing `data`.

    Inside the running bot this returns at once and the file is written a
    quarter of a second later on a worker thread (see above). Outside the bot
    (a script, or code with no event loop running) it writes straight away.
    """
    _pending["data"] = data
    _pending["generation"] += 1
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is None:
        _pending["dirty"] = False
        _write_text(json.dumps(data, indent=2), _pending["generation"])
        return
    _pending["dirty"] = True
    if _pending["loop"] is loop and (_pending["timer"] is not None or _pending["writing"]):
        return  # a write is already on its way and will pick this change up
    _pending["loop"] = loop
    _pending["writing"] = False
    _pending["timer"] = loop.call_later(SAVE_DELAY_SECONDS, _take_snapshot)


def _take_snapshot() -> None:
    _pending["timer"] = None
    if not _pending["dirty"]:
        return
    _pending["dirty"] = False
    generation = _pending["generation"]
    try:
        snapshot = json.dumps(_pending["data"])
    except Exception as error:  # noqa: BLE001
        print(f"data.json could not be saved: {error!r}")
        return
    loop = _pending["loop"]
    _pending["writing"] = True
    loop.create_task(_write_in_background(snapshot, generation, loop))


async def _write_in_background(snapshot: str, generation: int, loop) -> None:
    wait = SAVE_DELAY_SECONDS
    try:
        await asyncio.to_thread(_write_snapshot, snapshot, generation)
    except Exception as error:  # noqa: BLE001
        print(f"data.json could not be saved, trying again in {SAVE_RETRY_SECONDS:.0f} seconds: {error!r}")
        with _save_lock:
            if _pending["written"] == generation:
                _pending["written"] = generation - 1
        _pending["dirty"] = True
        wait = SAVE_RETRY_SECONDS
    finally:
        if _pending["loop"] is loop:
            _pending["writing"] = False
            if _pending["dirty"] and not loop.is_closed():
                _pending["timer"] = loop.call_later(wait, _take_snapshot)


def flush_pending_save() -> None:
    """Write any change still waiting, straight away. Runs by itself when the
    bot shuts down."""
    if not _pending["dirty"] or _pending["data"] is None:
        return
    _pending["dirty"] = False
    try:
        _write_text(json.dumps(_pending["data"], indent=2), _pending["generation"])
    except Exception as error:  # noqa: BLE001
        print(f"data.json could not be saved on shutdown: {error!r}")


atexit.register(flush_pending_save)


async def save_now(data) -> None:
    """Save data.json and only return once it is on disk (23 Dec 2026). For a
    note that must be there before something else happens, such as "about to
    post this message". The snapshot is taken here, on the bot's own thread,
    and written on a worker, so the bot does not stall. Raises if it could
    not be written. Outside a running bot it simply writes."""
    _pending["data"] = data
    _pending["generation"] += 1
    generation = _pending["generation"]
    _pending["dirty"] = False
    snapshot = json.dumps(data)
    try:
        await asyncio.to_thread(_write_snapshot, snapshot, generation)
    except Exception:
        with _save_lock:
            if _pending["written"] == generation:
                _pending["written"] = generation - 1
        _pending["dirty"] = True
        save_data(data)          # the usual later tries carry on
        raise


# Shared, in-memory copy every cog reads/writes.
data = load_data()


async def send_log(channel_id, guild, embed):
    """Small shared helper so every cog logs the same way.

    1 Oct 2026: every entry is also written to logs/bot.log on the bot host
    (even when no log channel is set), and an entry Discord refuses is
    reported in logs/errors.log instead of vanishing."""
    botlog.event("LOG CHANNEL ENTRY: " + botlog.describe_embed(embed))
    if not channel_id or guild is None:
        return
    channel = guild.get_channel(channel_id)
    if channel is None:
        botlog.warning(f"Log channel {channel_id} no longer exists; the entry above was not posted to Discord.")
        return
    try:
        await channel.send(embed=embed)
    except Exception as error:  # noqa: BLE001
        botlog.swallowed(f"posting to the log channel #{getattr(channel, 'name', channel_id)}", error)


def get_player(user_id: int) -> dict:
    """Get (creating if needed) a player's Steam-link record. Does not save.

    Only stores the Discord->Steam mapping; all stats live on the VPS Elo API."""
    key = str(user_id)
    if key not in data["players"]:
        data["players"][key] = {
            "steam_id": None,
            "steam_name": None,
            "cs_name": None,
        }
    # Records written before cs_name existed are missing the key entirely, and
    # they are the majority. Filled in here rather than left to every caller to
    # remember a .get() -- one forgotten one is a KeyError in a nickname sync.
    data["players"][key].setdefault("cs_name", None)
    return data["players"][key]


def is_proven_link(player: dict) -> bool:
    """True only for a Steam link the player proved they own.

    THE ONE RULE, used by everything that trusts a link: supporter roles,
    league teams, live numbers, and Discord nickname sync (24 Oct 2026 --
    name sync used to carry its own stricter copy, see below).

    /cs link and the join form let anyone type any Steam id, so those are
    never proof. Proven links come from the launcher's Connect Discord button
    (cogs/discord_link.py) or the VPS bridge (cogs/discord_bridge.py), which
    set steam_link_verified to True. Links made through the launcher before
    that flag existed have no flag at all, and are recognised by
    discord_username, which only the launcher flow sets.

    24 Oct 2026: Discord nicknames had stopped following launcher names for
    most long-standing players. Name sync checked steam_link_verified on its
    own and treated "no flag" as "not proven", so every player who linked
    before the flag existed was skipped for good, while their supporter role
    (which used this rule) worked fine.
    """
    if not isinstance(player, dict) or not player.get("steam_id"):
        return False
    flag = player.get("steam_link_verified")
    if flag is None:
        return bool(player.get("discord_username"))
    return flag is True


def discord_id_for_steam(steam_id: str):
    """Which Discord id (as a string), if any, is linked to this SteamID64 in
    the bot's own store. Shared by cogs/discord_link.py and
    cogs/discord_bridge.py, which used to carry identical copies."""
    # 7 Oct 2026: the first record with this Steam id used to win, even when
    # it was only typed in (/cs link or the join form, where anyone can type
    # any Steam id) and a later record was the one proven through the
    # launcher. The typed one then hid the real owner: the launcher was told
    # the wrong Discord account, the owner's name changes stopped reaching
    # Discord, and Disconnect in the launcher cleared the wrong record. A
    # proven link now wins (the same rule as is_proven_link in
    # cogs/supporter_roles.py); with no proven link the first record is
    # returned, as before.
    first = None
    for uid, player in data["players"].items():
        if isinstance(player, dict) and player.get("steam_id") == steam_id:
            if is_proven_link(player):
                return uid
            if first is None:
                first = uid
    return first


def display_name_for(player: dict) -> str:
    """The name a Discord nickname should be set to, for one player record.

    THE ORDER IS THE POINT. Their CS:GO Project username wins, because that
    is the name the game puts above their head and the name everyone in the
    server knows them by. The Steam persona is the fallback for players who
    linked through /cs link and have never launched the game, and for records
    made before the launcher sent a username at all.

    Returns "" when neither is known, which every caller treats as "leave their
    nickname alone".
    """
    if not isinstance(player, dict):
        return ""
    return (player.get("cs_name") or player.get("steam_name") or "").strip()


def is_moderator(guild, user):
    """True if user holds the configured staff role or is an admin."""
    if user is None or guild is None:
        return False
    member = guild.get_member(user.id)
    if member is None:
        return False
    if member.guild_permissions.administrator:
        return True
    role_id = data["config"].get("staff_role_id", MODERATOR_ROLE_ID)
    return any(role.id == role_id for role in member.roles)
