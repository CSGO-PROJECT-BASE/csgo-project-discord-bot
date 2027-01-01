import asyncio
import io
import os
import re
import time

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import botlog
from storage import data, save_data, get_player, display_name_for, is_proven_link
from shared import cs

# The Playstyle radar needs Pillow. If it is not installed the profile still
# works, just without the picture, rather than the whole cog failing to load.
try:
    from playstyle_card import render_playstyle_card
except Exception as exc:  # ImportError, or a broken Pillow install
    render_playstyle_card = None
    print(f"Playstyle card disabled ({exc}). Install Pillow: pip install Pillow")

# How often to poll Steam for updated persona names (Steam has no push, so we
# poll). Names are also refreshed whenever a /cs profile is viewed.
NAME_SYNC_MINUTES = 30
DISCORD_NICK_MAX = 32  # Discord caps nicknames at 32 characters.

# 10 Nov 2026: Discord nicknames only follow PROVEN Steam links (the
# launcher's Connect Discord button), never typed ones. Later the same day the
# /cs link command was removed altogether (the owner: the launcher now
# connects your account to Discord). Typed links stored before then, and the
# Steam account typed into the join form, are still read, but never rename.

STEAM64_RE = re.compile(r"^7656119\d{10}$")
STEAM_PROFILE_RE = re.compile(r"steamcommunity\.com/(?:profiles|id)/([^/\s]+)")
STEAM_API_KEY = (os.getenv("STEAM_API_KEY") or "").strip() or None  # optional - enables real Steam account verification
STEAM_XML_ID_RE = re.compile(r"<steamID64>\s*(7656119\d{10})\s*</steamID64>")

# Why the last resolve_steam_input call failed, in plain words, so staff
# commands can say more than "I couldn't read that Steam link" (28 Sep 2026).
LAST_RESOLVE_ERROR = ""

# The VPS Elo/stats service. Player stats (skill rating, rank tier, placement
# progress) come from here now, NOT from the bot's own data.json. Override the
# base URL in .env if the host/port ever changes.
ELO_API_BASE = os.getenv("ELO_API_BASE", "http://127.0.0.1:3100").rstrip("/")
ELO_PROFILE_PATH = "/v1/elo/profile"
ELO_LEADERBOARD_PATH = "/v1/elo/leaderboard"
# Match history route. Only its "stats" block (lifetime totals from
# elo_history) is used, for the Playstyle radar -- the same totals the
# launcher's profile page draws its radar from.
ELO_MATCHES_PATH = "/v1/elo/matches"
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=10)

# One reused HTTP session for VPS calls, created lazily inside the event loop.
# Reusing the connection pool (and keep-alive to the VPS) is noticeably faster
# than building a fresh ClientSession on every /cs profile or /cs leaderboard.
_session: aiohttp.ClientSession | None = None


def _get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=HTTP_TIMEOUT)
    return _session


async def fetch_steam_names(steam_ids) -> dict:
    """Batch-look-up current Steam persona names.

    Returns {steamid64: personaname} for every id Steam knows. Requires
    STEAM_API_KEY; returns {} without one. GetPlayerSummaries accepts up to 100
    ids per call, so large rosters are chunked."""
    if not STEAM_API_KEY:
        return {}
    ids = [sid for sid in dict.fromkeys(steam_ids) if sid]  # de-dupe, drop falsy
    if not ids:
        return {}

    url = "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/"
    names = {}
    for start in range(0, len(ids), 100):
        chunk = ids[start:start + 100]
        params = {"key": STEAM_API_KEY, "steamids": ",".join(chunk)}
        try:
            async with _get_session().get(url, params=params) as resp:
                if resp.status != 200:
                    continue
                payload = await resp.json(content_type=None)
        except Exception:
            continue
        for player in payload.get("response", {}).get("players", []):
            sid = player.get("steamid")
            persona = player.get("personaname")
            if sid and persona:
                names[sid] = persona
    return names


async def apply_nickname(guild: discord.Guild, discord_id: int, name: str):
    """Set a member's server nickname to `name`, if we're allowed and it
    actually changed. Silently skips the owner, higher-ranked members, and
    cases where the bot lacks Manage Nicknames.

    Returns True when the member now has that nickname, False when it could
    not be set (the owner, a higher role, or a missing permission).

    IT TAKES A NAME, NOT A STEAM NAME. It used to be called with the Steam
    persona from every call site, which is why the server filled up with Steam
    names: the game shows a player's CS:GO Project username, and that is the
    name people recognise them by. Callers now pass display_name_for(player),
    which prefers the CS:GO Project username and falls back to Steam.
    """
    if guild is None or not name:
        return False
    member = guild.get_member(discord_id)
    if member is None:
        return False
    nick = name[:DISCORD_NICK_MAX]
    if member.nick == nick:
        return True
    # Discord never lets anyone, bot or not, change the server owner's
    # nickname, so do not even try.
    if guild.owner_id == discord_id:
        return False
    try:
        await member.edit(nick=nick, reason="CS:GO Project name sync")
        return True
    except (discord.Forbidden, discord.HTTPException):
        # Role hierarchy / missing permission. Nothing we can do; the stored
        # names are still updated so the roster stays accurate.
        return False


async def _resolve_vanity(session, vanity: str):
    """A custom /id/<name> link to a SteamID64. Asks the Steam Web API first;
    if that doesn't work (no key, key refused, Steam API down) it reads the
    profile's public XML page, which needs no key (28 Sep 2026)."""
    global LAST_RESOLVE_ERROR
    api_problem = ""
    if STEAM_API_KEY:
        url = "https://api.steampowered.com/ISteamUser/ResolveVanityURL/v1/"
        params = {"key": STEAM_API_KEY, "vanityurl": vanity}
        try:
            async with session.get(url, params=params, timeout=10) as resp:
                if resp.status != 200:
                    api_problem = f"Steam refused the bot's STEAM_API_KEY (HTTP {resp.status})"
                else:
                    payload = await resp.json(content_type=None)
                    answer = (payload or {}).get("response", {})
                    if answer.get("success") == 1 and answer.get("steamid"):
                        return answer["steamid"]
                    api_problem = f"Steam has no profile with the custom link '{vanity}'"
        except Exception as exc:
            api_problem = f"the Steam API didn't answer ({exc.__class__.__name__})"
    try:
        async with session.get(f"https://steamcommunity.com/id/{vanity}/", params={"xml": "1"}, timeout=10) as resp:
            if resp.status == 200:
                m = STEAM_XML_ID_RE.search(await resp.text())
                if m:
                    return m.group(1)
    except Exception as error:
        botlog.swallowed("profiles._resolve_vanity", error)
    LAST_RESOLVE_ERROR = api_problem or f"Steam has no profile with the custom link '{vanity}'"
    return None


async def resolve_steam_input(raw: str):
    """
    Accepts a raw SteamID64, a steamcommunity.com/profiles/<id> URL, or a
    vanity steamcommunity.com/id/<name> URL. Returns (steam_id64, display_name)
    or (None, None) if it can't be resolved.

    If STEAM_API_KEY is set, this also verifies the account exists via the
    Steam Web API and resolves vanity URLs to a real SteamID64. Without a
    key, only raw SteamID64s and /profiles/ URLs are accepted (format-checked
    only, not verified against Steam).
    """
    global LAST_RESOLVE_ERROR
    LAST_RESOLVE_ERROR = ""
    raw = raw.strip()

    steam_id = None
    vanity = None

    if STEAM64_RE.match(raw):
        steam_id = raw
    else:
        match = STEAM_PROFILE_RE.search(raw)
        if match:
            candidate = match.group(1)
            if STEAM64_RE.match(candidate):
                steam_id = candidate
            else:
                vanity = candidate

    if not steam_id and not vanity:
        LAST_RESOLVE_ERROR = "it isn't a Steam profile link or a 17-digit SteamID64"
        return None, None

    # The module's shared session (keep-alive to Steam), rather than a new
    # session and connection pool for every /cs link and join application.
    session = _get_session()
    if vanity:
        steam_id = await _resolve_vanity(session, vanity)
        if not steam_id:
            return None, None

    if not STEAM_API_KEY:
        return steam_id, None

    url = "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/"
    params = {"key": STEAM_API_KEY, "steamids": steam_id}
    try:
        async with session.get(url, params=params, timeout=10) as resp:
            payload = await resp.json()
            players = payload.get("response", {}).get("players", [])
            if not players:
                return None, None
            return steam_id, players[0].get("personaname")
    except Exception:
        return steam_id, None


# ------------------------------------------------------------
# Steam links are kept as Steam64 ids (11 Nov 2026)
# ------------------------------------------------------------
# The owner: "Convert it to their steam 64 id cause that never changes". A
# profile link or a custom /id/ name can be changed by the player at any time;
# the 17-digit Steam64 id never changes. So a Steam account typed into the
# join form is saved as its Steam64 id when the player is approved
# (cogs/verification.py), and any older stored link that is not a Steam64 id
# is converted once at start-up. A saved link like this still never renames
# anybody and never gets a role: only proven launcher links do.

STEAM_ID_BASE = 76561197960265728          # Steam64 id of account number 0
STEAM2_RE = re.compile(r"^STEAM_[0-5]:([01]):(\d+)$", re.IGNORECASE)   # STEAM_0:1:12345
STEAM3_RE = re.compile(r"^\[?U:1:(\d+)\]?$", re.IGNORECASE)            # [U:1:24691]
BARE_VANITY_RE = re.compile(r"^[A-Za-z0-9_-]{2,32}$")                   # just the custom name
# Pause between start-up conversions that have to ask Steam, so a long list
# never floods Steam with requests.
CONVERT_PAUSE_SECONDS = 1.0


async def steam64_for(value):
    """The 17-digit Steam64 id (as text) for a Steam account written any way a
    player might: a Steam64 id, a profile link, a custom /id/ link or just the
    custom name, STEAM_0:x:y or [U:1:n]. None when it cannot be worked out.
    Uses resolve_steam_input above for links and custom names."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    if STEAM64_RE.match(text):
        return text
    match = STEAM2_RE.match(text)
    if match:
        candidate = str(STEAM_ID_BASE + int(match.group(2)) * 2 + int(match.group(1)))
        return candidate if STEAM64_RE.match(candidate) else None
    match = STEAM3_RE.match(text)
    if match:
        candidate = str(STEAM_ID_BASE + int(match.group(1)))
        return candidate if STEAM64_RE.match(candidate) else None
    if BARE_VANITY_RE.match(text) and not text.isdigit():
        text = f"https://steamcommunity.com/id/{text}/"
    try:
        steam_id, _name = await resolve_steam_input(text)
    except Exception as error:  # noqa: BLE001 - an odd answer from Steam
        botlog.swallowed(f"working out the Steam64 id for {text!r}", error)
        return None
    steam_id = str(steam_id or "")
    return steam_id if STEAM64_RE.match(steam_id) else None


def _needs_steam(text: str) -> bool:
    """True when turning this into a Steam64 id means asking Steam."""
    return not (STEAM64_RE.match(text) or STEAM2_RE.match(text) or STEAM3_RE.match(text))


async def convert_stored_links() -> dict:
    """Turn every stored Steam link in data.json that is not a Steam64 id into
    one. Each stored value is only ever tried once: a value that could not be
    converted is left exactly as it is, logged, and remembered under
    "steam_link_ids" -> "left" so later start-ups do not try it again.
    Nothing else in the record changes (no proven flag, no name, no role)."""
    state = data.setdefault("steam_link_ids", {})
    left = state.setdefault("left", {})
    result = {"converted": [], "left": []}
    for uid, player in list(data.get("players", {}).items()):
        if not isinstance(player, dict):
            continue
        value = player.get("steam_id")
        if value is None or value == "" or (isinstance(value, str) and STEAM64_RE.match(value)):
            continue
        text = str(value).strip()
        if left.get(str(uid)) == text:
            continue  # tried before and could not be converted
        if _needs_steam(text) and CONVERT_PAUSE_SECONDS:
            await asyncio.sleep(CONVERT_PAUSE_SECONDS)
        steam_id = await steam64_for(text)
        if steam_id:
            player["steam_id"] = steam_id
            left.pop(str(uid), None)
            result["converted"].append(str(uid))
            botlog.decision("steam links", f"Discord {uid}: stored Steam link {text!r} saved as Steam64 id {steam_id}")
        else:
            left[str(uid)] = text
            result["left"].append(str(uid))
            botlog.decision("steam links", f"Discord {uid}: stored Steam link {text!r} could not be turned into "
                            "a Steam64 id, so it was left as it is")
    state["last_run"] = int(time.time())
    if result["converted"] or result["left"]:
        save_data(data)
        botlog.event(f"Steam links at start-up: {len(result['converted'])} turned into Steam64 ids, "
                     f"{len(result['left'])} could not be and were left as they are.")
    return result


# ------------------------------------------------------------
# VPS Elo API
# ------------------------------------------------------------

async def fetch_elo_profile(steam_id: str):
    """GET the VPS profile for one SteamID64. Returns the parsed JSON dict,
    or None on any network/parse error."""
    url = f"{ELO_API_BASE}{ELO_PROFILE_PATH}"
    try:
        async with _get_session().get(url, params={"steamId": steam_id}) as resp:
            if resp.status != 200:
                return None
            return await resp.json(content_type=None)
    except Exception:
        return None


async def fetch_playstyle_stats(steam_id: str):
    """GET the lifetime totals behind the Playstyle radar (all seasons).

    Returns the "stats" dict (matches, wins, losses, kills, deaths, damage,
    rounds, headshots, headshotMatches), or None if the host could not answer.
    limit=1 because only the totals are wanted, not the match list."""
    url = f"{ELO_API_BASE}{ELO_MATCHES_PATH}"
    try:
        async with _get_session().get(url, params={"steamId": steam_id, "limit": 1}) as resp:
            if resp.status != 200:
                return None
            payload = await resp.json(content_type=None)
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return None
    stats = payload.get("stats")
    return stats if isinstance(stats, dict) else None


async def fetch_leaderboard(limit: int):
    """GET the VPS leaderboard. Returns a list of entry dicts (already sliced
    to `limit`), or None on error. Tolerant of a few likely response shapes
    since the exact schema isn't pinned down yet."""
    url = f"{ELO_API_BASE}{ELO_LEADERBOARD_PATH}"
    try:
        async with _get_session().get(url, params={"limit": limit}) as resp:
            if resp.status != 200:
                return None
            payload = await resp.json(content_type=None)
    except Exception:
        return None

    entries = None
    if isinstance(payload, list):
        entries = payload
    elif isinstance(payload, dict):
        for key in ("leaderboard", "entries", "players", "results", "data", "rankings"):
            value = payload.get(key)
            if isinstance(value, list):
                entries = value
                break
    if entries is None:
        return None
    return entries[:limit]


def _first(entry: dict, *keys):
    """Return the first present, non-None value among the given keys."""
    for key in keys:
        if key in entry and entry[key] is not None:
            return entry[key]
    return None


def _format_rating(value):
    """Show a whole number without a trailing .0, otherwise as-is."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


# The card of one player's stats.
def build_profile_embed(member: discord.Member, profile: dict) -> discord.Embed:
    embed = discord.Embed(title=f"{member.display_name}'s Profile", color=discord.Color.blue())
    embed.set_thumbnail(url=member.display_avatar.url)

    rating_visible = profile.get("ratingVisible")
    skill_rating = profile.get("skillRating")
    rank_tier = profile.get("rankTier")
    played = profile.get("placementMatchesPlayed", 0) or 0
    required = profile.get("placementMatchesRequired", 0) or 0

    if rating_visible and skill_rating is not None:
        embed.add_field(name="Skill Rating", value=_format_rating(skill_rating), inline=True)
        embed.add_field(name="Rank", value=str(rank_tier) if rank_tier is not None else "Unranked", inline=True)
    else:
        remaining = max(required - played, 0)
        embed.add_field(name="Status", value="In placement matches", inline=True)
        embed.add_field(
            name="Placements",
            value=f"{played}/{required} played" + (f" ({remaining} to go)" if remaining else ""),
            inline=True,
        )

    steam_id = profile.get("steamId")
    if steam_id:
        embed.add_field(
            name="Steam",
            value=f"[Profile](https://steamcommunity.com/profiles/{steam_id})",
            inline=True,
        )
    embed.set_footer(text="Stats provided by the CS:GO Project servers")
    return embed


# The part for player stats: their card, the leaderboard and linking Steam.
class Profiles(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        # 11 Nov 2026: stored Steam links become Steam64 ids, once, at start-up.
        self.convert_links_at_start.start()
        if STEAM_API_KEY:
            self.sync_steam_names.start()
        else:
            print(
                "STEAM_API_KEY not set - Steam name auto-sync is disabled "
                "(linked names won't refresh and nicknames won't update)."
            )

    async def cog_unload(self):
        self.sync_steam_names.cancel()
        self.convert_links_at_start.cancel()
        global _session
        if _session is not None and not _session.closed:
            await _session.close()
            _session = None

    # ------------------------------------------------------------
    # Steam name auto-sync
    #
    # Steam doesn't push name changes, so we poll GetPlayerSummaries for every
    # linked player on a timer, update the stored steam_name, and rename their
    # Discord nickname to match so the roster always maps in-game name -> Discord.
    # Also runs opportunistically on /cs profile.
    # ------------------------------------------------------------

    @tasks.loop(minutes=NAME_SYNC_MINUTES)
    async def sync_steam_names(self):
        # An error that escapes a tasks.loop stops it for good, silently, and
        # nicknames would then never sync again until a restart. Guarded so a
        # bad pass is logged and the next one runs as normal.
        try:
            await self._sync_steam_names_once()
        except Exception as error:  # noqa: BLE001
            print(f"Steam name sync pass failed, trying again next time: {error!r}")

    # Reads the Steam names of all linked players again.
    async def _sync_steam_names_once(self):
        linked = {uid: p for uid, p in data["players"].items() if p.get("steam_id")}
        if not linked:
            return

        names = await fetch_steam_names([p["steam_id"] for p in linked.values()])

        changed = False
        for uid, player in linked.items():
            # The stored Steam persona is still refreshed -- it is the roster's
            # fallback and it is what a player with no CS:GO Project account
            # is known by. A Steam lookup that failed simply leaves it alone.
            new_name = names.get(player["steam_id"]) if names else None
            if new_name and new_name != player.get("steam_name"):
                player["steam_name"] = new_name
                changed = True

            # 10 Nov 2026: ONLY PROVEN LINKS ARE RENAMED. A link typed into
            # /cs link or the join form is not proof of owning that Steam
            # account, so renaming from it let anyone take another player's
            # name by typing their Steam id (the owner's 24 Oct rule). Their
            # stored Steam name above is still refreshed for everything else.
            if not is_proven_link(player):
                continue

            # THE NICKNAME IS THE PREFERRED NAME, NOT THE STEAM ONE, and this
            # line is the whole reason nicknames kept reverting. This loop used
            # to apply the Steam persona to every linked member every thirty
            # minutes, so anything else -- a CS:GO Project username set at
            # link time, a nickname a moderator fixed by hand -- lasted until
            # the next pass and then went back to the Steam name.
            preferred = display_name_for(player)
            if not preferred:
                continue
            for guild in self.bot.guilds:
                await apply_nickname(guild, int(uid), preferred)

        if changed:
            save_data(data)

    @sync_steam_names.before_loop
    async def before_sync_steam_names(self):
        await self.bot.wait_until_ready()

    @tasks.loop(count=1)
    async def convert_links_at_start(self):
        try:
            await convert_stored_links()
        except Exception as error:  # noqa: BLE001
            botlog.problem("Turning stored Steam links into Steam64 ids failed; nothing else is affected", error)

    @convert_links_at_start.before_loop
    async def before_convert_links_at_start(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------
    # Linking (maps a Discord user to a SteamID64 so we know which
    # account to query the VPS for)
    # ------------------------------------------------------------

    # 10 Nov 2026: /cs link (typing in a Steam id) and /cs unlink were
    # removed. The launcher's Connect Discord and Disconnect buttons make and
    # remove the link now (cogs/discord_link.py), and only that proves the
    # Steam account is theirs.

    # ------------------------------------------------------------
    # Profile / Leaderboard  (stats fetched live from the VPS)
    # ------------------------------------------------------------

    # Command: shows a player's stats.
    @cs.command(name="profile", description="View a player's stats")
    async def profile(self, interaction: discord.Interaction, user: discord.Member = None):
        member = user or interaction.user
        player = get_player(member.id)
        steam_id = player.get("steam_id")

        if not steam_id:
            who = "You haven't" if member == interaction.user else f"{member.display_name} hasn't"
            await interaction.response.send_message(
                f"{who} linked a Steam account yet. Open the CS:GO Project launcher and press "
                "Connect Discord (Settings, Discord).", ephemeral=True
            )
            return

        # Public reply in-channel; defer non-ephemerally since we hit the network.
        await interaction.response.defer()

        # Fetch the rating, the Playstyle totals and the current Steam name in
        # parallel so none of them adds to the wait.
        if STEAM_API_KEY:
            profile_data, playstyle_stats, names = await asyncio.gather(
                fetch_elo_profile(steam_id),
                fetch_playstyle_stats(steam_id),
                fetch_steam_names([steam_id]),
            )
            new_name = names.get(steam_id)
            if new_name and new_name != player.get("steam_name"):
                player["steam_name"] = new_name
                save_data(data)
            # Same rule as the 30-minute loop: refresh what Steam says, but
            # rename to the PREFERRED name, so viewing somebody's profile
            # cannot quietly undo their CS:GO Project username.
            # 10 Nov 2026: and, like the loop, only for a proven link.
            preferred = display_name_for(player)
            if preferred and is_proven_link(player):
                await apply_nickname(interaction.guild, member.id, preferred)
        else:
            profile_data, playstyle_stats = await asyncio.gather(
                fetch_elo_profile(steam_id),
                fetch_playstyle_stats(steam_id),
            )

        if not profile_data or profile_data.get("ok") is False:
            await interaction.followup.send(
                "Couldn't reach the stats server right now. Please try again in a moment.", ephemeral=True
            )
            return

        embed = build_profile_embed(member, profile_data)

        # The Playstyle radar, as a picture under the embed. If the totals
        # could not be fetched the profile still goes out without it.
        card = None
        if playstyle_stats is not None:
            try:
                scored_maps = int(playstyle_stats.get("matches") or 0)
            except (TypeError, ValueError):
                scored_maps = 0
            if scored_maps <= 0:
                embed.add_field(
                    name="Playstyle",
                    value="No scored maps yet. Play a match and the playstyle chart shows up here.",
                    inline=False,
                )
            elif render_playstyle_card is not None:
                try:
                    # Drawing takes a fraction of a second; keep it off the
                    # event loop so the bot never stalls while it happens.
                    png = await asyncio.to_thread(render_playstyle_card, playstyle_stats)
                    card = discord.File(io.BytesIO(png), filename="playstyle.png")
                    embed.set_image(url="attachment://playstyle.png")
                except Exception as exc:
                    print(f"Playstyle card failed for {steam_id}: {exc}")

        if card is not None:
            await interaction.followup.send(embed=embed, file=card)
        else:
            await interaction.followup.send(embed=embed)

    # Command: shows the top players.
    @cs.command(name="leaderboard", description="Show the top players")
    async def leaderboard(self, interaction: discord.Interaction, limit: app_commands.Range[int, 1, 25] = 10):
        await interaction.response.defer()
        entries = await fetch_leaderboard(limit)

        if entries is None:
            await interaction.followup.send(
                "Couldn't reach the stats server right now. Please try again in a moment.", ephemeral=True
            )
            return
        if not entries:
            await interaction.followup.send("No ranked players yet.")
            return

        # Reverse map: SteamID64 -> linked Discord member (for nicer names).
        steam_to_discord = {
            p.get("steam_id"): int(uid)
            for uid, p in data["players"].items()
            if p.get("steam_id")
        }

        lines = []
        for i, entry in enumerate(entries, start=1):
            steam_id = _first(entry, "steamId", "steam_id", "steamid", "id")
            rating = _first(entry, "skillRating", "rating", "elo", "mmr", "score")
            tier = _first(entry, "rankTier", "tier", "rank", "rankName")

            name = None
            discord_id = steam_to_discord.get(str(steam_id)) if steam_id is not None else None
            if discord_id is not None and interaction.guild is not None:
                member = interaction.guild.get_member(discord_id)
                if member:
                    name = member.display_name
            if not name:
                name = _first(entry, "personaName", "displayName", "name", "username") or (
                    f"`{steam_id}`" if steam_id is not None else "Unknown"
                )

            rating_str = f" — {_format_rating(rating)}" if rating is not None else ""
            tier_str = f" ({tier})" if tier is not None else ""
            lines.append(f"**#{i}** {name}{rating_str}{tier_str}")

        embed = discord.Embed(
            title="🏆 Leaderboard",
            description="\n".join(lines),
            color=discord.Color.gold(),
        )
        embed.set_footer(text="Stats provided by the CS:GO Project servers")
        await interaction.followup.send(embed=embed)


async def setup_cog(bot: commands.Bot):
    cog = Profiles(bot)
    await bot.add_cog(cog)
    cog.profile.binding = cog
    cog.leaderboard.binding = cog
