"""
The checking half of join verification: where each fact about an applicant
comes from, and the one function that turns those facts into a decision.

There is no Discord code in this file on purpose. It fetches and it decides,
and nothing else, so the rules can be tested without a bot running and the
Discord side (cogs/verification.py) stays about buttons, roles and messages.

WHERE EACH FACT COMES FROM

  1. Steam Web API  Always asked, because only Steam knows playtime and bans.
                    Profile visibility, CS hours, VAC bans and game bans.
                    Hours are added up from BOTH Counter-Strike entries on
                    Steam: app 730 (CS2, which also holds everyone's CS:GO
                    hours from before CS2 came out) and app 4465480, the
                    separate "Counter-Strike:Global Offensive" Valve put
                    back on Steam in 2026 (1 Oct 2026: only 730 was read,
                    so a player with 174 hours there was told 4 hours).

  2. Rank helper    Our own program on the host (RANK_HELPER_URL). It asks
                    Valve's CS2 game servers for the current Premier rating
                    and every Premier season medal, which is what makes "any
                    previous season counts" checkable. Valve only answers
                    about the helper's Steam friends.

  Optional, only if their keys are set in .env:
     FACEIT Data API  (FACEIT_API_KEY)  official current levels, CS2 and CS:GO
     Leetify API      (LEETIFY_API_KEY) official current Premier, the best
                      Premier from their recent matches, and FACEIT bans
     CrossBan         (CROSSBAN_API_TOKEN) the ban list shared between Discord
                      servers, looked up by the applicant's Discord account and
                      Steam account (17 Oct 2026; see crossban_api.py)
     CSTracker        (CSST_API_KEY) CSTracker's suspected cheater score (its
                      "trust rating", 0 to 100, low means suspicious), the
                      reasons behind it, and the VAC live count, through
                      csst.at's official API (22 Nov 2026, see below)

     FastCup          (13 Dec 2026, no key needed) only when the player puts a
                      FastCup profile link in the form. The bot reads that
                      profile's public page, the same page anyone sees in a
                      browser, for the CS2 5v5 rating and the Steam account the
                      profile is linked to. The rating only counts when that
                      Steam account is the one they applied with. FastCup has
                      no public API, and the bot does not use the private one
                      behind their site. FastCup only shows the current rating,
                      not past seasons.

  13 Dec 2026: Esportal was asked for too, but esportal.com now sends every
  page, its old player lookup included, to Fragnet Arena.

  14 Dec 2026: Esportal's players moved to Esplay (esplay.com), and Esplay
  ratings ARE readable: Leetify tracks Esplay matches, and each match in the
  Leetify API's "recent_matches" list has data_source "esplay" and the Esplay
  rating after that match in "rank". The best of those counts (any Esplay
  rating by default, the way Esportal Silver was its lowest rank). This needs
  LEETIFY_API_KEY, and only shows Esplay matches Leetify has seen, so it only
  ever lets people in; it never turns anyone down.

  4 Nov 2026: the cstracker.gg and csst.at page readers were taken out. Both
  sites block robots (Cloudflare), so they mostly failed and sent players to a
  mod. Their links are still shown at the bottom of every review.

  22 Nov 2026: the trust rating and VAC live count are back, this time from
  csst.at's official API with a key snek (who runs csst.at) gave us, so it is
  not blocked like the old page readers were. The key only opens one thing:
  GET https://api.csst.at/<SteamID64>/cstracker with "Authorization: Bearer
  <key>". It answers 404 when CSTracker does not know the player. A player
  CSTracker has never seen is NOT sent to a mod for that (the trust rating
  stays a hint unless "No trust rating goes to review" is switched on).

SEASON MEDALS. Each Premier season medal has a colour. The colour is the highest rating band reached that season:
  1 grey 0-4,999   2 light blue 5,000-9,999   3 blue 10,000-14,999
  4 purple 15,000-19,999   5 pink 20,000-24,999   6 red 25,000-29,999
  7 gold 30,000+
So a blue or better medal proves 10,000+ in some season. A light blue medal
proves 5,000-9,999, which cannot say whether 7,500 was reached, so on its own
it sends the applicant to an admin rather than guessing either way.

Every source failing never produces a denial on its own.
"""
from __future__ import annotations

import asyncio
import html as html_lib
import re
from datetime import datetime, timezone
import os

import aiohttp

import crossban_api
# The rules are in their own file (19 Dec 2026). The verification files and the
# tests keep using them as verify_sources.<name>, so they are all brought in.
from cogs.verify_rules import (  # noqa: F401
    CHEATER_CHECKS, CSTRACKER_SOURCE, FASTCUP_SOURCE, MEDAL_BANDS, MEDAL_NAMES, RANK_HELPER_PROFILE, VALVE_SOURCE,
    Decision, Evidence, Thresholds, decide, rank_summary)

STEAM_API_KEY = os.getenv("STEAM_API_KEY")
FACEIT_API_KEY = os.getenv("FACEIT_API_KEY")
LEETIFY_API_KEY = os.getenv("LEETIFY_API_KEY")
# 22 Nov 2026: csst.at API key (from snek, who runs csst.at). Only opens the
# cstracker endpoint, which gives CSTracker's suspected cheater score.
CSST_API_KEY = (os.getenv("CSST_API_KEY") or "").strip()
# Our own rank helper (the "rank helper" folder, run on the host server): reads
# Premier ratings and season medals straight from the CS2 game servers.
RANK_HELPER_URL = (os.getenv("RANK_HELPER_URL") or "").rstrip("/")
RANK_HELPER_TOKEN = os.getenv("RANK_HELPER_TOKEN")

CSTRACKER = "https://cstracker.gg"
CSSTAT = "https://csst.at"
CSST_API = "https://api.csst.at"
# CSTracker's own names for its warning signs, in plain words for staff.
CSTRACKER_SIGNS = {
    "spotting_to_damage_ms": "reaction time (seen to first damage)",
    "crosshair_placement_degrees": "crosshair placement",
    "average_aim_offset_degrees": "aim offset",
    "accuracy_within_vision_cone_percent": "accuracy on players in view",
    "kd_ratio": "K/D ratio",
    "average_hltv_rating_2": "HLTV rating",
    "kast_percent": "KAST",
    "adr": "damage per round",
    "average_afk_duration_seconds_per_match": "time AFK",
    "average_team_damage_per_match": "team damage",
    "vaclive_count": "VAC live count",
}
# 13 Dec 2026: FastCup public profile pages (see the note at the top).
FASTCUP = "https://fastcup.net"
STEAM_API = "https://api.steampowered.com"
FACEIT_API = "https://open.faceit.com/data/v4"
LEETIFY_API = "https://api-public.cs-prod.leetify.com"

CS_APP_ID = 730        # CS2. Also holds CS:GO hours from before CS2 replaced it.
CSGO_APP_ID = 4465480  # "Counter-Strike:Global Offensive", back on Steam as its own game in 2026.
CS_APP_IDS = (CS_APP_ID, CSGO_APP_ID)  # hours on both are added together

# Small community services (our rank helper, csst.at). Never hammer them:
# at most this many applicants are checked at the same moment.
_CHECK_SLOTS = asyncio.Semaphore(2)

HTTP_TIMEOUT = aiohttp.ClientTimeout(total=15)
# 10 Nov 2026: our rank helper gets its own, longer wait. It asks Valve's game
# servers for one player at a time and can take about 13.5 seconds each, so
# with two applicants at once the second waited for the first and often ran
# past the 15 seconds above, then went to a mod. 40 seconds covers two in a
# row with room to spare. Only the rank helper call uses this; every other
# source keeps 15 seconds. The player is never left without an answer while
# this runs: every button, form and command that starts a check tells Discord
# "thinking" first, and Discord then allows 15 minutes for the answer.
RANK_HELPER_TIMEOUT = aiohttp.ClientTimeout(total=40)
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/140.0 Safari/537.36 CsgoProjectVerify/1.0"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}


def _count(value) -> int | None:
    """A whole number of something from a website, or None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1e9:
        return None
    return int(value)


# --- Steam -------------------------------------------------------------------

# Asks Steam about the account: age, hours, bans.
async def check_steam(session, ev: Evidence) -> None:
    name = "Steam"
    if not STEAM_API_KEY:
        ev.sources[name] = "skipped (STEAM_API_KEY not set)"
        return
    try:
        async with session.get(
            f"{STEAM_API}/ISteamUser/GetPlayerSummaries/v2/",
            params={"key": STEAM_API_KEY, "steamids": ev.steam_id},
        ) as resp:
            # 28 Sep 2026: a refused key used to read as "account not found".
            if resp.status in (401, 403):
                ev.sources[name] = f"error (Steam refused the bot's STEAM_API_KEY, HTTP {resp.status})"
                return
            if resp.status != 200:
                ev.sources[name] = f"error (Steam answered HTTP {resp.status})"
                return
            summary = await resp.json(content_type=None)
        players = (summary or {}).get("response", {}).get("players", [])
        if not players:
            ev.sources[name] = "error (account not found)"
            return
        p = players[0]
        ev.steam_name = p.get("personaname")
        ev.profile_url = p.get("profileurl")
        ev.profile_public = p.get("communityvisibilitystate") == 3

        async with session.get(
            f"{STEAM_API}/ISteamUser/GetPlayerBans/v1/",
            params={"key": STEAM_API_KEY, "steamids": ev.steam_id},
        ) as resp:
            bans = await resp.json(content_type=None) if resp.status == 200 else None
        b = ((bans or {}).get("players") or [None])[0]
        # 20 Dec 2026: only real numbers count. Without them the bans stay
        # unknown, which goes to a mod, instead of reading as "no bans".
        if b and _count(b.get("NumberOfVACBans")) is not None and _count(b.get("NumberOfGameBans")) is not None:
            ev.vac_bans = _count(b["NumberOfVACBans"])
            ev.game_bans = _count(b["NumberOfGameBans"])
            if ev.vac_bans or ev.game_bans:
                ev.days_since_last_ban = b.get("DaysSinceLastBan")

        if ev.profile_public:
            async with session.get(
                f"{STEAM_API}/IPlayerService/GetOwnedGames/v1/",
                params={
                    "key": STEAM_API_KEY,
                    "steamid": ev.steam_id,
                    "include_played_free_games": 1,
                    "include_free_sub": 1,
                    "appids_filter[0]": CS_APP_ID,
                    "appids_filter[1]": CSGO_APP_ID,
                },
            ) as resp:
                owned_status = resp.status
                owned = await resp.json(content_type=None) if resp.status == 200 else None
            r = (owned or {}).get("response")
            if owned_status != 200:
                # 7 Oct 2026: an error answer from Steam (busy, rate limited)
                # used to be read as "game details are private", and the player
                # was told to change a setting that was already right. It is
                # now "could not check": game_details_public stays unknown and
                # decide() sends the hours to an admin.
                ev.sources[name] = f"partly (Steam did not answer about playtime, HTTP {owned_status})"
                return
            if r is None or r == {}:
                # Steam answers with an empty object when game details are hidden.
                ev.game_details_public = False
            else:
                played = {app: 0 for app in CS_APP_IDS}
                for g in r.get("games", []) or []:
                    if g.get("appid") in played:
                        played[g["appid"]] = g.get("playtime_forever", 0) or 0
                minutes = sum(played.values())
                if minutes == 0:
                    # Anyone with a rank has CS hours. Zero almost always means
                    # "Always keep my total playtime private" is ticked, so it is
                    # treated as hidden (the player can fix it) rather than as
                    # zero hours (which would be a denial).
                    ev.game_details_public = False
                else:
                    ev.game_details_public = True
                    ev.hours = round(minutes / 60, 1)
                    ev.hours_cs2 = round(played[CS_APP_ID] / 60, 1)
                    ev.hours_csgo = round(played[CSGO_APP_ID] / 60, 1)
        ev.sources[name] = "ok"
    except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as exc:
        ev.sources[name] = f"error ({exc.__class__.__name__})"


# --- Our own rank helper (Valve's game servers) -----------------------------------

async def check_valve_gc(session, ev: Evidence) -> None:
    """Premier rating (this season) and every Premier season medal, from the
    CS2 game servers through our own rank helper. The medals are what makes
    "7,500 in ANY season" checkable."""
    name = VALVE_SOURCE
    if not RANK_HELPER_URL:
        return
    headers = {"Authorization": f"Bearer {RANK_HELPER_TOKEN}"} if RANK_HELPER_TOKEN else {}
    try:
        async with session.get(
            f"{RANK_HELPER_URL}/v1/profile", params={"steamId": ev.steam_id}, headers=headers,
            timeout=RANK_HELPER_TIMEOUT,
        ) as resp:
            status = resp.status
            try:
                body = await resp.json(content_type=None)
            except ValueError:
                body = None
        body = body if isinstance(body, dict) else {}
        if status == 401:
            ev.sources[name] = "error (wrong RANK_HELPER_TOKEN)"
            return
        if body.get("notFriend"):
            ev.valve_friend_needed = str(body.get("helperSteamId") or "") or "unknown"
            ev.sources[name] = "waiting (the player hasn't added our Steam account as a friend)"
            return
        if status != 200 or not body.get("ok"):
            ev.sources[name] = f"error ({body.get('error') or f'HTTP {status}'})"
            return
        premier = body.get("premier")
        if isinstance(premier, int) and premier > 0:
            ev.premier_current = premier
            ev.offer_premier(premier, f"{name} (this season)")
        for medal in body.get("medals") or []:
            season, colour = medal.get("season"), medal.get("colour")
            if isinstance(season, int) and isinstance(colour, int) and colour > 0:
                key = str(season)
                ev.season_medals[key] = max(colour, ev.season_medals.get(key, 0))
        ev.sources[name] = "ok"
    except (asyncio.TimeoutError, aiohttp.ClientError) as exc:
        ev.sources[name] = f"error ({exc.__class__.__name__})"


# --- Optional official APIs ------------------------------------------------------

# Asks FACEIT about the account.
async def check_faceit_api(session, ev: Evidence) -> None:
    name = "FACEIT API"
    if not FACEIT_API_KEY:
        return
    headers = {"Authorization": f"Bearer {FACEIT_API_KEY}"}
    try:
        for game in ("cs2", "csgo"):
            async with session.get(
                f"{FACEIT_API}/players",
                params={"game": game, "game_player_id": ev.steam_id},
                headers=headers,
            ) as resp:
                if resp.status == 404:
                    continue
                if resp.status != 200:
                    ev.sources[name] = f"error (HTTP {resp.status})"
                    return
                body = await resp.json(content_type=None)
            if body.get("nickname"):
                ev.faceit_nickname = ev.faceit_nickname or body["nickname"]
            for g in ("cs2", "csgo"):
                lvl = ((body.get("games") or {}).get(g) or {}).get("skill_level")
                ev.offer_faceit(int(lvl) if lvl else None, f"{name} ({g})")
            # Active FACEIT bans go to a mod (28 Sep 2026).
            if body.get("player_id"):
                async with session.get(
                    f"{FACEIT_API}/players/{body['player_id']}/bans", headers=headers,
                ) as resp:
                    bans = await resp.json(content_type=None) if resp.status == 200 else None
                if not isinstance(bans, dict) or not isinstance(bans.get("items"), list):
                    # 20 Dec 2026: said on the report, instead of looking clean.
                    ev.sources[name] = "partly (FACEIT did not answer about bans)"
                    return
                for ban in bans["items"]:
                    ends = str(ban.get("ends_at") or "")
                    if not ends or ends > datetime.now(timezone.utc).isoformat():
                        ev.other_platform_bans.append(
                            f"FACEIT ({ban.get('reason') or ban.get('type') or 'ban'})"
                        )
            ev.sources[name] = "ok"
            return
        ev.sources[name] = "not found"
    except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as exc:
        ev.sources[name] = f"error ({exc.__class__.__name__})"



def _is_premier_match(match: dict) -> bool:
    """True when a Leetify recent match carries a Premier rating.

    Premier ratings are the only ranks in the thousands: old Competitive and
    Wingman ranks go 0 to 18, FACEIT levels 1 to 10. FACEIT matches (where
    the number can be an Elo) and Wingman or map Competitive matches are left
    out by name first."""
    kind = str(match.get("rank_type") or "").lower()
    source = str(match.get("data_source") or "").lower()
    if "faceit" in kind or "faceit" in source:
        return False
    if _is_esplay_match(match):
        return False   # 14 Dec 2026: Esplay ratings are in the thousands too
    if "premier" in kind:
        return True
    if "wingman" in kind or "competitive" in kind:
        return False
    rank = match.get("rank")
    return isinstance(rank, (int, float)) and rank >= 1000


def _is_esplay_match(match: dict) -> bool:
    """14 Dec 2026: a Leetify recent match played on Esplay (or the old
    Esportal, which Esplay replaced)."""
    text = f"{match.get('data_source') or ''} {match.get('rank_type') or ''}".lower()
    return "esplay" in text or "esportal" in text


def leetify_best_esplay(matches) -> int | None:
    """Highest Esplay rating among Leetify's recent matches, or None."""
    best = None
    for m in matches or []:
        if not isinstance(m, dict) or not _is_esplay_match(m):
            continue
        rank = m.get("rank")
        if isinstance(rank, (int, float)) and rank > 0:
            best = max(best or 0, int(rank))
    return best


def leetify_best_premier(matches) -> int | None:
    """Highest Premier rating among Leetify's recent matches, or None."""
    best = None
    for m in matches or []:
        if not isinstance(m, dict) or not _is_premier_match(m):
            continue
        rank = m.get("rank")
        if isinstance(rank, (int, float)) and rank > 0:
            best = max(best or 0, int(rank))
    return best


# Asks Leetify about the account.
async def check_leetify_api(session, ev: Evidence) -> None:
    name = "Leetify API"
    if not LEETIFY_API_KEY:
        return
    try:
        async with session.get(
            f"{LEETIFY_API}/v3/profile",
            params={"steam64_id": ev.steam_id},
            headers={"_leetify_key": LEETIFY_API_KEY},
        ) as resp:
            if resp.status == 404:
                ev.sources[name] = "not found"
                return
            if resp.status != 200:
                ev.sources[name] = f"error (HTTP {resp.status})"
                return
            body = await resp.json(content_type=None)
        ranks = body.get("ranks") or {}
        ev.offer_premier(ranks.get("premier"), name)
        ev.offer_faceit(ranks.get("faceit"), name)
        for ban in body.get("bans") or []:
            ev.other_platform_bans.append(f"{ban.get('platform', 'unknown')} since {str(ban.get('banned_since', '?'))[:10]}")
        # 4 Nov 2026: the best rating comes from the rank each recent match
        # ended on. Leetify's official docs show those ranks sit in the
        # profile's own "recent_matches" list. The 29 Sep version asked
        # /v3/profile/matches instead, but that list has no rank in it at all,
        # so the best rating was never found and only the current one counted.
        best = leetify_best_premier(body.get("recent_matches"))
        ev.offer_premier(best, f"{name} recent matches")
        ev.offer_esplay(leetify_best_esplay(body.get("recent_matches")), f"{name} recent Esplay matches")
        ev.sources[name] = "ok"
    except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as exc:
        ev.sources[name] = f"error ({exc.__class__.__name__})"


async def check_cstracker_api(session, ev: Evidence) -> None:
    """22 Nov 2026: CSTracker's suspected cheater score (trust rating), what
    moved it, and the VAC live count, from csst.at's official API.

    The answer looks like:
      {"steamid": "...",
       "trust_rating": {"score": 0-100, "updated_at": "...",
                        "factors": [{"explanation": "K/D ratio", "impact_percent": -2.3}, ...]},
       "telemetry": {"match_count": 61,
                     "stats": {"kd_ratio": {"value": 2.04, "sus_factor": "normal|orange|red"}, ...,
                               "vaclive_count": {"value": 0, "sus_factor": "normal"}}},
       "matches": [...]}
    and 404 when CSTracker has never seen the player."""
    name = CSTRACKER_SOURCE
    if not CSST_API_KEY:
        return
    try:
        async with session.get(
            f"{CSST_API}/{ev.steam_id}/cstracker",
            headers={"Authorization": f"Bearer {CSST_API_KEY}", "Accept": "application/json"},
        ) as resp:
            status = resp.status
            if status == 404:
                ev.sources[name] = "not found (CSTracker does not know this player)"
                return
            if status in (401, 403):
                ev.sources[name] = f"error (csst.at refused the bot's CSST_API_KEY, HTTP {status})"
                return
            if status == 429:
                ev.sources[name] = "error (csst.at says too many requests, try Recheck later)"
                return
            if status != 200:
                ev.sources[name] = f"error (csst.at answered HTTP {status})"
                return
            body = await resp.json(content_type=None)
        # 20 Dec 2026: "all fine" with rubbish in it counts as no answer. A
        # player without a rating is fine, as long as there are numbers at all.
        body = body if isinstance(body, dict) else {}
        this_player = str(body.get("steamid") or ev.steam_id) == ev.steam_id
        rating, telemetry = body.get("trust_rating") or {}, body.get("telemetry") or {}
        stats = (telemetry.get("stats") or {}) if isinstance(telemetry, dict) else None
        vaclive = (stats.get("vaclive_count") or {}) if isinstance(stats, dict) else None
        flags = _count(vaclive.get("value")) if isinstance(vaclive, dict) else None
        if flags and this_player:
            ev.offer_vaclive(flags)  # a flag counts, whatever else is wrong with the answer
        score = rating.get("score") if isinstance(rating, dict) else None
        if (not this_player or not isinstance(rating, dict) or not isinstance(vaclive, dict)
                or (score is not None and (_count(score) is None or score > 100))
                or (vaclive.get("value") is not None and flags is None)
                or (score is None and flags is None and _count(telemetry.get("match_count")) is None)):
            ev.sources[name] = "error (odd answer from csst.at)"
            return
        ev.offer_vaclive(flags)
        if score is not None:
            ev.offer_trust(float(score), name)
        factors = rating.get("factors")
        factors = [f for f in factors if isinstance(f, dict)] if isinstance(factors, list) else []
        factors.sort(key=lambda f: f.get("impact_percent") or 0)
        for f in factors:
            impact = f.get("impact_percent")
            if isinstance(impact, (int, float)) and impact < 0 and f.get("explanation"):
                ev.trust_reasons.append(f"{f['explanation']} {impact:.1f}%")
        for key, stat in stats.items():
            if isinstance(stat, dict) and stat.get("sus_factor") == "red" and key != "vaclive_count":
                ev.red_signs.append(CSTRACKER_SIGNS.get(key, key.replace("_", " ")))
        ev.sources[name] = "ok"
    except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as exc:
        ev.sources[name] = f"error ({exc.__class__.__name__})"


# ---------------------------------------------------------------------------
# The whole check, in the community's order
# ---------------------------------------------------------------------------

# --- FastCup (13 Dec 2026) ----------------------------------------------------

_FASTCUP_LINK = re.compile(r"fastcup\.net/(?:[a-z0-9]+/)?id(\d{1,10})\b", re.I)
_TAG = re.compile(r"<!--.*?-->|<[^>]+>", re.S)
_RATING = re.compile(r"(?:\bRating|Рейтинг)\s*:?\s*(\d[\d ,]{0,7})", re.I)
_STEAM_LINK = re.compile(r"steamcommunity\.com/profiles/(\d{17})")


def fastcup_profile_id(raw: str | None) -> str | None:
    """The FastCup player number from whatever the player typed, for example
    https://fastcup.net/cs2/id3451883, fastcup.net/id3451883 or
    cs2.fastcup.net/id3451883. None for a blank, "N/A" or anything else."""
    m = _FASTCUP_LINK.search(raw or "")
    return m.group(1) if m else None


_NOTHING_TYPED = {"", "-", "n/a", "na", "none", "no", "nope", "nothing", "dont have", "don't have", "x", "/", "."}


def fastcup_link_unreadable(raw: str | None) -> str | None:
    """22 Dec 2026 review: what the player typed in the FastCup box when it is
    not a link we can read (so the check can go to a mod, never a denial).
    None when they typed nothing, "N/A" and the like, or a readable link."""
    typed = " ".join(str(raw or "").split())
    if typed.lower().strip(" .!") in _NOTHING_TYPED or fastcup_profile_id(typed):
        return None
    return typed[:100]


def fastcup_profile_url(profile_id: str) -> str:
    return f"{FASTCUP}/cs2/id{profile_id}"


def parse_fastcup_page(html: str) -> tuple[int | None, str | None]:
    """(CS2 5v5 rating, SteamID64 the profile is linked to) from a FastCup
    public profile page. Either is None when the page does not show it."""
    steam = _STEAM_LINK.search(html or "")
    text = " ".join(html_lib.unescape(_TAG.sub(" ", html or "")).split())
    rating = None
    m = _RATING.search(text)
    if m:
        digits = re.sub(r"\D", "", m.group(1))
        if digits:
            rating = int(digits)
    return rating, (steam.group(1) if steam else None)


# Reads a FastCup profile.
async def check_fastcup(session, ev: Evidence, profile_id: str) -> None:
    url = fastcup_profile_url(profile_id)
    ev.fastcup_url = url
    async with session.get(url, headers={**BROWSER_HEADERS, "Accept-Language": "en"}) as r:
        if r.status == 404:
            ev.sources[FASTCUP_SOURCE] = "not found (no such profile)"
            return
        if r.status != 200:
            ev.sources[FASTCUP_SOURCE] = f"error (HTTP {r.status})"
            return
        html = await r.text()
    rating, steam = parse_fastcup_page(html)
    if steam is None:
        ev.sources[FASTCUP_SOURCE] = "error (page did not show the Steam account)"
        return
    if steam != ev.steam_id:
        ev.fastcup_other_steam = steam
        ev.sources[FASTCUP_SOURCE] = "profile belongs to another Steam account"
        return
    if rating is None:
        ev.sources[FASTCUP_SOURCE] = "ok (no 5v5 rating yet)"
        return
    ev.fastcup_rating = rating
    ev.sources[FASTCUP_SOURCE] = "ok"


def _merge_part(ev: Evidence, part: Evidence) -> None:
    """Fold what one source found (collected into its own Evidence) into the
    applicant's Evidence.

    Parts are merged in a fixed order (Steam, our rank helper, FACEIT
    API, Leetify API, CSTracker), and every value goes through the same offer_* rules as
    before, so the result is exactly what asking them one after another gave,
    down to which site is named as the source of the best rank or the trust
    rating. If a field is ever added to Evidence and a collector sets it, it
    must be merged here too.
    """
    for name in ("steam_name", "profile_url", "profile_public", "game_details_public",
                 "hours", "hours_cs2", "hours_csgo", "vac_bans", "game_bans",
                 "days_since_last_ban", "premier_current",
                 "valve_friend_needed", "fastcup_rating", "fastcup_url",
                 "fastcup_other_steam"):
        value = getattr(part, name)
        if value is not None:
            setattr(ev, name, value)
    ev.offer_premier(part.premier_best, part.premier_best_source)
    ev.offer_faceit(part.faceit_best_level, part.faceit_best_source)
    ev.offer_esplay(part.esplay_best, part.esplay_best_source)
    ev.offer_trust(part.trust, part.trust_source)
    ev.trust_reasons.extend(part.trust_reasons)
    ev.red_signs.extend(part.red_signs)
    ev.offer_vaclive(part.vaclive_flags)
    if part.faceit_nickname:
        ev.faceit_nickname = ev.faceit_nickname or part.faceit_nickname
    for season, colour in part.season_medals.items():
        ev.season_medals[season] = max(colour, ev.season_medals.get(season, 0))
    ev.other_platform_bans.extend(part.other_platform_bans)
    ev.crossbans.extend(part.crossbans)
    ev.sources.update(part.sources)


async def gather_evidence(steam_id: str, th: Thresholds, fastcup_id: str | None = None) -> Evidence:
    ev = Evidence(steam_id=steam_id)
    async with _CHECK_SLOTS:
        # A fresh HTTP session for each applicant, on purpose. (A session
        # shared by all checks was tried on 7 Oct 2026 and taken out again the
        # same day: a connection left open from the last applicant can have
        # gone stale, and a source that fails for that reason sends an honest
        # player to a manual review. A check takes 10 to 40 seconds, so the
        # fraction of a second saved was not worth that.)
        async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT, headers=BROWSER_HEADERS) as session:
            # Steam (privacy, hours, bans), our rank helper and the optional
            #    official APIs are different websites that do not depend on
            #    each other, so they are asked at the same time instead of one
            #    after another (28 Sep 2026: the wait is now the slowest of
            #    them, not all of them added up). Each site still gets its own
            #    requests one at a time, exactly as before. Every source fills
            #    its own record, and the records are merged in the old order.
            # 28 Sep 2026: our own rank helper (Valve's game servers) joins
            # them. Sources we control come first when merging.
            # 22 Nov 2026: CSTracker's suspected cheater score (csst.at API)
            # is asked at the same time as the rest.
            # 13 Dec 2026: FastCup is only asked when the player gave a link.
            checks = [check_steam, check_valve_gc, check_faceit_api,
                      check_leetify_api, check_cstracker_api]
            labels = ["Steam", VALVE_SOURCE, "FACEIT API", "Leetify API", CSTRACKER_SOURCE]
            if not th.rank_on:
                # 20 Dec 2026: rank rule off. The rank helper only knows ranks
                # and takes up to 40 seconds. FACEIT and Leetify stay: they
                # also know about bans.
                del checks[1], labels[1]
                fastcup_id = None
            parts = [Evidence(steam_id=steam_id) for _ in checks]
            jobs = [check(session, part) for check, part in zip(checks, parts)]
            if fastcup_id:
                parts.append(Evidence(steam_id=steam_id))
                labels.append(FASTCUP_SOURCE)
                jobs.append(check_fastcup(session, parts[-1], fastcup_id))
            results = await asyncio.gather(*jobs, return_exceptions=True)
            for index, result in enumerate(results):
                if isinstance(result, BaseException):
                    if not isinstance(result, Exception):
                        raise result  # cancelled or shutting down: stop the check
                    # An error nobody expected in one source (a site answering
                    # with something odd, say) counts as that source failing,
                    # the same as a timeout does. It no longer stops the whole
                    # check and leaves the player stuck at "checking". Whatever
                    # that source had half-collected is thrown away.
                    print(f"verification source {labels[index]} failed: {result!r}")
                    url = parts[index].fastcup_url
                    parts[index] = Evidence(steam_id=steam_id, fastcup_url=url)
                    parts[index].sources[labels[index]] = f"error ({result.__class__.__name__})"
            for part in parts:
                _merge_part(ev, part)
    return ev


async def ask_again(ev: Evidence, discord_id=None) -> None:
    """Ask only the cheater checks that did not answer once more, and fold the
    answer in (20 Dec 2026)."""
    for name in ev.unanswered():
        part = Evidence(steam_id=ev.steam_id)
        try:
            if name == CSTRACKER_SOURCE:
                async with _CHECK_SLOTS, aiohttp.ClientSession(
                        timeout=HTTP_TIMEOUT, headers=BROWSER_HEADERS) as session:
                    await check_cstracker_api(session, part)
            else:
                # CrossBan can ask for long waits of its own; a player is waiting.
                part = await asyncio.wait_for(crossban_part(ev.steam_id, discord_id), 60)
        except Exception as error:  # noqa: BLE001 - still no answer
            part = Evidence(steam_id=ev.steam_id)
            part.sources[name] = f"error ({error.__class__.__name__})"
        _merge_part(ev, part)


def cannot_tell(ev: Evidence, rec: dict) -> str:
    """For checking somebody again: the checks that were silent, in words, or
    "" when all is known. Also looks at what held them up before, because a
    ban that can't be seen now is not a ban that has gone (20 Dec 2026)."""
    silent = [CHEATER_CHECKS[name][0] for name in ev.unanswered()]
    if ev.vac_bans is None and ev.game_bans is None and not str(ev.sources.get("Steam") or "").startswith("skipped"):
        silent.append("Steam (about bans)")
    before = " ".join(str(reason) for reason in rec.get("reasons") or [])
    if ("VAC live flag(s)" in before and ev.vaclive_flags is None
            and CSTRACKER_SOURCE not in ev.unanswered()):
        silent.append("CSTracker (about VAC live flags)")
    for name, word in (("FACEIT API", "FACEIT"), ("Leetify API", "Leetify")):
        if "Banned on another platform" in before and str(ev.sources.get(name) or "").startswith(("error", "partly")):
            silent.append(word)
    return " and ".join(silent)


def worth_asking_again(ev: Evidence) -> bool:
    """False when every silent check said our key is wrong: waiting won't help."""
    return any(not re.search(r"\b40[13]\b", ev.sources[name]) for name in ev.unanswered())


async def crossban_part(steam_id: str, discord_id=None) -> Evidence:
    """17 Oct 2026: CrossBan, looked up by the applicant's Discord account (when
    known) and their Steam account. Asked alongside gather_evidence() and
    merged into it with _merge_part. Never raises: a failure is noted in the
    sources and counts as no ban found (every source failing never denies)."""
    part = Evidence(steam_id=steam_id)
    if not crossban_api.is_set_up():
        part.sources["CrossBan"] = "not set up"
        return part
    try:
        part.crossbans = await crossban_api.lookup(discord_id, [steam_id])
        part.sources["CrossBan"] = "ok"
    except crossban_api.CrossbanError as error:
        part.sources["CrossBan"] = f"error ({error.status or error.detail})"
    except Exception as error:  # noqa: BLE001 - an odd answer must not stop the check
        part.sources["CrossBan"] = f"error ({error.__class__.__name__})"
    return part


def links_for(steam_id: str) -> dict:
    return {
        "Steam": f"https://steamcommunity.com/profiles/{steam_id}",
        "cstracker.gg": f"{CSTRACKER}/players/{steam_id}",
        "csst.at": f"{CSSTAT}/profile/{steam_id}",
        "Leetify": f"https://leetify.com/app/profile/{steam_id}",
    }
