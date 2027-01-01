"""
The Steam <-> Discord link, start to finish, inside the bot.

WHY IT LIVES HERE. The launcher has always had a "Connect Discord" button, and
it has never worked, because the half it calls was never built: it asks a
backend for an authorise URL, the player approves in their browser, and the
backend's OAuth callback is supposed to record the pairing. No such backend
existed. cogs/discord_bridge.py -- the endpoints the backend was meant to call
once it was done -- has been sitting here waiting for a caller that never came.

The bot is the right home for it, for one decisive reason and several small
ones. The decisive one: the bot is the only thing in the whole system that can
actually set a nickname, because it holds the gateway connection and the Manage
Nicknames permission. Everything else would have to hand the job back here
anyway. The small ones: it is already on the public internet (webapp.py binds
0.0.0.0 on the host panel's one exposed port), it already has an HTTP server to
add routes to, it already stores the player records, and it is already
somewhere you deploy to.

So this cog replaces the missing backend rather than adding a third moving
part. discord_bridge.py stays exactly as it is -- it is still the way an
EXTERNAL service could push a link in, and nothing about it changes.

THE FLOW, end to end:

  1. The launcher calls  GET /v1/discord/authorize-url?steamId=...&name=...
     and gets back a Discord authorise URL. `name` is their CS:GO Project
     username, remembered against the one-time `state` so the nickname can be
     set the moment they come back.
  2. The player's browser opens that URL and they press Authorize.
  3. Discord sends them to  GET /v1/discord/callback?code=...&state=...
     which exchanges the code for a token, asks Discord who they are, records
     the pairing, renames them in the server, and shows a page saying so.
  4. The launcher polls  GET /v1/discord/status?steamId=...  and sees the link.
     (11 Nov 2026: the launcher asks the community HOST, and the host asks
     here with DISCORD_STATUS_TOKEN. See "WHO MAY READ A LINK" below.)

NAME CHANGES (27 Sep 2026). Whenever a player changes their name in the
launcher -- their first free choice, or a Name Change bought in the Shop --
the launcher calls  POST /v1/discord/name-sync  with {"steamId": "..."}.
The poke carries NO NAME. The bot reads the name from the host's own public
profile route (ELO_API_BASE/v1/elo/profile, field displayName) and applies
that, so a forged poke can only make the bot re-apply the correct name. Only
launcher-proven links (steam_link_verified) are renamed, the same rule the
supporter roles follow, so a /cs link to somebody else's Steam id cannot
borrow their in-game name. A catch-up pass every 30 minutes does the same for
every proven link, in case a poke was lost while the bot was down. The
name-sync route and the catch-up work even when the OAuth settings below are
missing.

WHAT IT NEEDS IN .env  (all three, or the routes are not registered at all):

  DISCORD_CLIENT_ID       the application's Client ID   (public)
  DISCORD_CLIENT_SECRET   the application's Client Secret (NEVER ships in the
                          launcher -- this is the entire reason the exchange
                          happens on a server rather than on a player's PC)
  DISCORD_OAUTH_REDIRECT  the public URL of the callback below, character for
                          character identical to the one registered in the
                          Discord developer portal. Discord compares it as a
                          string; one trailing slash and every link fails with
                          "Invalid OAuth2 redirect_uri".

Fail-closed, like every other route here: without all three the cog prints why
and registers nothing, so a half-configured bot cannot half-work.
"""
import html
import os
import secrets
import time
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

from storage import (data, save_data, get_player, display_name_for, discord_id_for_steam,
                     is_proven_link)
from webapp import get_app, bearer_ok
from discord.ext import tasks

from cogs.profiles import apply_nickname, fetch_elo_profile, ELO_API_BASE

CLIENT_ID = os.getenv("DISCORD_CLIENT_ID")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET")
REDIRECT_URI = os.getenv("DISCORD_OAUTH_REDIRECT")

DISCORD_API = "https://discord.com/api/v10"
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=10)

# How long a player has to finish authorising before their attempt expires.
# Ten minutes is generous for "click the button, press Authorize" and short
# enough that abandoned attempts do not pile up in memory forever.
STATE_TTL_SECONDS = 600

# In flight, not on disk: one entry per player who has pressed Connect and not
# yet come back. Losing them on a bot restart is correct -- a restart means
# anyone mid-flow has to press Connect again, which takes a second, and the
# alternative is writing single-use tokens into data.json.
#
#   state -> {"steam_id": str, "cs_name": str, "created": float}
_pending: dict[str, dict] = {}
# 7 Oct 2026: the most attempts kept at once. The authorise address needs no
# sign-in, so without a limit somebody calling it over and over could fill the
# bot's memory inside the ten minutes an attempt is kept. When the table is
# full the oldest attempt is dropped (that player presses Connect again).
MAX_PENDING = 5000


# 7 Oct 2026: PROOF OF WHO IS ASKING.
#
# Connect and disconnect used to take a Steam id and nothing else. Anyone who
# knew a player's Steam id could link that player's account to their OWN
# Discord (and so collect that player's Supporter role and name), or
# disconnect somebody else's Discord.
#
# The launcher now gets a one-use ticket from the community host, which only
# gives one to a launcher that has proved who it is, and sends it here with
# the Steam id. The bot asks the host whose ticket it is
# (ELO_API_BASE/v1/discord/ticket-check) and only carries on when the host
# names the same Steam id. A ticket works once and lasts five minutes.
#
# DISCORD_LINK_REQUIRE_TICKET=0 in .env switches the check off. That is only
# for the short time between updating the bot and the host: with it off the
# old hole is open again.
REQUIRE_TICKET = (os.getenv("DISCORD_LINK_REQUIRE_TICKET", "1").strip() != "0")
TICKET_CHECK_PATH = "/v1/discord/ticket-check"
NEEDS_UPDATE_MESSAGE = (
    "Discord could not check that this is your account. Update the launcher and try again. "
    "If it still fails, tell staff: the community host may need updating."
)


# 11 Nov 2026: WHO MAY READ A LINK.
#
# GET /v1/discord/status used to answer anybody. Anyone who knew a player's
# Steam id could read that player's Discord id and Discord name from it.
#
# Now only the community host asks it. Player launchers ask the host, which
# checks who they are and only tells them about their own account (admins can
# look anyone up), and the host asks here with this password:
#
#   DISCORD_STATUS_TOKEN=<a long random password>
#
# in .env, and the same password in csgo_project_discord_status.cfg beside
# the host exe. The check is only switched on once the line is in .env, so the
# owner can update the host and the launchers first and add the line last.
# Until then the old open route keeps working (and the bot says so at start).
#
# The same password opens GET /v1/discord/links, the list of every proven link,
# which the host copies once a day so it keeps each player's Discord id for
# matching bans later. That route does not exist at all without the password.
STATUS_TOKEN = (os.getenv("DISCORD_STATUS_TOKEN") or "").strip()


def status_allowed(request) -> bool:
    """True when this caller may read a link: always while DISCORD_STATUS_TOKEN
    is not set (the old behaviour, for the switch-over), otherwise only with
    "Authorization: Bearer <DISCORD_STATUS_TOKEN>", compared in constant time."""
    if not STATUS_TOKEN:
        return True
    return bearer_ok(request, STATUS_TOKEN)


def unauthorised() -> web.Response:
    return web.json_response({"ok": False, "error": "unauthorized"}, status=401)


def proven_links() -> list[dict]:
    """Every launcher-proven link, for GET /v1/discord/links. Typed links
    (join form, old /cs link) are never in it."""
    out = []
    for discord_id, player in list(data["players"].items()):
        if not isinstance(player, dict) or not is_proven_link(player):
            continue
        steam_id = str(player.get("steam_id") or "").strip()
        if not steam_id.isdigit() or not str(discord_id).isdigit():
            continue
        out.append({
            "steamId": steam_id,
            "discordUserId": str(discord_id),
            "discordUsername": player.get("discord_username") or "",
        })
    return out


async def _ticket_owner(ticket: str):
    """The Steam id (as text) the host made this ticket for.

    "" when the host says the ticket is unknown, used or too old. None when
    the host could not be asked at all (down, or too old to know tickets).
    """
    if len(ticket) != 32 or any(c not in "0123456789abcdef" for c in ticket):
        return ""
    url = f"{ELO_API_BASE}{TICKET_CHECK_PATH}"
    try:
        async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
            async with session.get(url, params={"ticket": ticket}) as resp:
                if resp.status != 200:
                    return None
                body = await resp.json(content_type=None)
    except Exception as e:
        print(f"discord_link: could not ask the host about a ticket: {e!r}")
        return None
    if not isinstance(body, dict):
        return None
    owner = str(body.get("steamId") or "").strip()
    return owner if owner.isdigit() and owner != "0" else ""


async def _caller_proved(steam_id: str, ticket: str):
    """None when the caller has proved they are `steam_id` (or the check is
    switched off). Otherwise (http status, message) to answer with."""
    if not REQUIRE_TICKET:
        return None
    if not ticket:
        return 403, NEEDS_UPDATE_MESSAGE
    owner = await _ticket_owner(ticket)
    if owner is None:
        return 503, "The community host could not be reached to check your account. Try again shortly."
    if owner != steam_id:
        return 403, "That request could not be matched to your account. Press the button again."
    return None


def _sweep_pending() -> None:
    """Drop expired attempts. Called on every mint, so the table stays small
    without a background task existing solely to tidy a dictionary."""
    cutoff = time.time() - STATE_TTL_SECONDS
    for state in [s for s, entry in _pending.items() if entry["created"] < cutoff]:
        _pending.pop(state, None)


# Which Discord id, if any, is linked to this SteamID64. One copy in
# storage.py, shared with cogs/discord_bridge.py.
_discord_id_for_steam = discord_id_for_steam


# How often every proven link is re-checked against the host, in case a
# launcher's name-sync poke was lost (bot down, network blip).
NAME_CATCHUP_MINUTES = 30
# One poke per player per few seconds is plenty: a rename is a rare event, and
# this stops somebody hammering the route from making the bot hammer Discord.
NAME_SYNC_MIN_GAP_SECONDS = 3
_name_sync_last: dict[str, float] = {}
# 17 Dec 2026: the route has no password (every player's launcher pokes it,
# and a launcher can't keep one secret), so it is also capped as a whole: at
# most this many pokes a minute that reach the host. A rename is rare; a flood
# is somebody hammering the port, and the 30-minute catch-up fixes anything
# that is turned away.
NAME_SYNC_MAX_PER_MINUTE = 60
_name_sync_recent: list[float] = []
# Held so the loop object is not garbage collected.
_name_catchup_loop = None


async def sync_cs_name(bot, steam_id: str) -> dict:
    """Read this Steam account's CS:GO Project name from the host and put
    it on the linked member's stored record and Discord nickname.

    Returns a small summary: whether a proven link exists, the name the host
    gave, and whether a nickname was actually set.
    """
    discord_id = _discord_id_for_steam(steam_id)
    player = data["players"].get(discord_id) if discord_id else None
    if player is None:
        return {"linked": False, "renamed": False}
    if not is_proven_link(player):
        # A /cs link is a claim, not proof. Never give such a member somebody
        # else's in-game name.
        #
        # 24 Oct 2026: this used to test steam_link_verified on its own, so a
        # launcher link made before that flag existed (no flag, but a
        # discord_username) was never renamed again. It now uses the same rule
        # as supporter roles (storage.is_proven_link).
        return {"linked": True, "verified": False, "renamed": False}

    profile = await fetch_elo_profile(steam_id)
    name = ""
    if isinstance(profile, dict) and profile.get("ok") is not False:
        name = str(profile.get("displayName") or "").strip()
    if not name:
        # The host could not be asked, or predates the displayName field.
        return {"linked": True, "verified": True, "renamed": False, "reason": "no_name"}

    if player.get("cs_name") != name:
        player["cs_name"] = name
        save_data(data)

    preferred = display_name_for(player)
    renamed = False
    if preferred:
        await bot.wait_until_ready()
        for guild in bot.guilds:
            if guild.get_member(int(discord_id)) is not None:
                if await apply_nickname(guild, int(discord_id), preferred):
                    renamed = True
    return {"linked": True, "verified": True, "renamed": renamed, "name": name}


def link_status(steam_id: str) -> dict:
    """What /v1/discord/status tells the launcher about one Steam account.

    24 Oct 2026: a Steam id that was only TYPED into the join form or /cs link
    used to be reported as linked. The launcher then never showed its Connect
    Discord screen, so the link was never proven, and the bot (rightly) never
    put that player's launcher name on Discord -- which is why most players'
    Discord names stopped following their launcher names. Such a link is now
    "not linked", so the launcher asks them to press Connect Discord once; the
    callback then marks that same record as proven.
    """
    discord_id = _discord_id_for_steam(steam_id)
    player = data["players"].get(discord_id) if discord_id else None
    if player is None:
        return {"linked": False, "discordUserId": "", "discordUsername": ""}
    if not is_proven_link(player):
        return {"linked": False, "discordUserId": "", "discordUsername": "",
                "reason": "not_proven"}
    return {
        "linked": True,
        # A snowflake is a 64-bit integer and is not safe as a JSON number on
        # the other side, so it crosses as text -- the same rule every Steam id
        # in this system follows.
        "discordUserId": str(discord_id),
        "discordUsername": player.get("discord_username") or "",
    }


def _register_name_sync(bot) -> None:
    """The launcher's rename poke, and the 30-minute catch-up. Registered
    whether or not the OAuth settings are present."""
    global _name_catchup_loop

    # The launcher asks for a player's Discord name and picture.
    async def handle_name_sync(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)
        steam_id = str(body.get("steamId") or "").strip()
        # 17 Dec 2026: a real SteamID64 only (17 digits starting 7656119).
        if not (steam_id.isdigit() and len(steam_id) == 17 and steam_id.startswith("7656119")):
            return web.json_response({"ok": False, "error": "bad_steam_id"}, status=400)

        now = time.time()
        if len(_name_sync_last) > 2000:
            for key in [k for k, t in _name_sync_last.items() if now - t > 60]:
                _name_sync_last.pop(key, None)
        if now - _name_sync_last.get(steam_id, 0) < NAME_SYNC_MIN_GAP_SECONDS:
            return web.json_response({"ok": True, "throttled": True})
        # Only a proven link can cost a call to the host or Discord, so only
        # those count toward the cap; anything else is answered at once.
        discord_id = _discord_id_for_steam(steam_id)
        player = data["players"].get(discord_id) if discord_id else None
        if player is not None and is_proven_link(player):
            _name_sync_recent[:] = [t for t in _name_sync_recent if now - t < 60]
            if len(_name_sync_recent) >= NAME_SYNC_MAX_PER_MINUTE:
                return web.json_response({"ok": True, "throttled": True})
            _name_sync_recent.append(now)
        _name_sync_last[steam_id] = now

        try:
            result = await sync_cs_name(bot, steam_id)
        except Exception as error:
            print(f"discord_link: name sync for {steam_id} failed: {error!r}")
            return web.json_response({"ok": False, "error": "sync_failed"}, status=500)
        return web.json_response({"ok": True, **result})

    @tasks.loop(minutes=NAME_CATCHUP_MINUTES)
    async def name_catchup():
        steam_ids = [p.get("steam_id") for p in list(data["players"].values())
                     if is_proven_link(p)]
        for steam_id in steam_ids:
            try:
                await sync_cs_name(bot, str(steam_id))
            except Exception as error:
                print(f"discord_link: name catch-up for {steam_id} failed: {error!r}")

    @name_catchup.before_loop
    async def before_name_catchup():
        await bot.wait_until_ready()

    get_app().router.add_post("/v1/discord/name-sync", handle_name_sync)
    name_catchup.start()
    _name_catchup_loop = name_catchup
    print("Discord name sync registered: POST /v1/discord/name-sync, catch-up every "
          f"{NAME_CATCHUP_MINUTES} minutes")


def _register_links_route() -> None:
    """GET /v1/discord/links for the community host (11 Nov 2026). Only
    registered when DISCORD_STATUS_TOKEN is set, and always behind it."""
    if not STATUS_TOKEN:
        return

    async def handle_links(request: web.Request) -> web.Response:
        if not bearer_ok(request, STATUS_TOKEN):
            return unauthorised()
        return web.json_response({"ok": True, "links": proven_links()})

    get_app().router.add_get("/v1/discord/links", handle_links)
    print("Discord links route registered: GET /v1/discord/links (host only, DISCORD_STATUS_TOKEN)")


def _page(title: str, message: str, ok: bool = True) -> web.Response:
    """The page the PLAYER sees after authorising.

    They arrive here in a browser, from a game launcher, having pressed a
    button. A raw JSON blob or a bare 400 is a dead end for them -- this says
    what happened and what to do next, in words, and tells them to go back to
    the launcher, which is where the next thing happens.
    """
    colour = "#4ade80" if ok else "#f87171"
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CS:GO Project</title>
<style>
  body {{ margin:0; min-height:100vh; display:flex; align-items:center;
         justify-content:center; background:#0b1017; color:#e6edf6;
         font-family:"Segoe UI",system-ui,-apple-system,sans-serif; padding:24px; }}
  .card {{ max-width:460px; background:#121a26; border:1px solid #1f2a3a;
           border-radius:14px; padding:32px; text-align:center; }}
  h1 {{ margin:0 0 12px; font-size:22px; color:{colour}; }}
  p {{ margin:0; line-height:1.6; color:#9fb0c6; }}
</style></head>
<body><div class="card"><h1>{title}</h1><p>{message}</p></div></body></html>"""
    return web.Response(text=html, content_type="text/html",
                        status=200 if ok else 400)


async def setup_cog(bot):
    # First, and unconditionally: renames follow the launcher even on a bot
    # whose OAuth settings are not filled in yet.
    _register_name_sync(bot)
    _register_links_route()
    if STATUS_TOKEN:
        print("Discord status route: only the community host may ask (DISCORD_STATUS_TOKEN is set).")
    else:
        print("  WARNING: DISCORD_STATUS_TOKEN is not set - GET /v1/discord/status answers anyone who "
              "knows a Steam id. Add it to .env once the host and launchers are updated.")

    missing = [name for name, value in (
        ("DISCORD_CLIENT_ID", CLIENT_ID),
        ("DISCORD_CLIENT_SECRET", CLIENT_SECRET),
        ("DISCORD_OAUTH_REDIRECT", REDIRECT_URI),
    ) if not value]
    if missing:
        print(
            "Discord link flow DISABLED - missing in .env: " + ", ".join(missing) +
            ". The launcher's Connect Discord button will not work until these are set."
        )
        # Answer the launcher with the reason instead of a bare 404, so the
        # player (and staff) see what is wrong rather than "try again".
        reason = ("Discord linking is not switched on in the community's Discord bot yet. "
                  "Staff: the bot's .env is missing " + ", ".join(missing) + " (see DISCORD-LINK-SETUP.md).")

        async def handle_disabled(request: web.Request) -> web.Response:
            return web.json_response({"ok": False, "error": reason}, status=503)

        async def handle_status_disabled(request: web.Request) -> web.Response:
            if not status_allowed(request):
                return unauthorised()
            return web.json_response({"ok": False, "error": reason}, status=503)

        app = get_app()
        app.router.add_get("/v1/discord/authorize-url", handle_disabled)
        app.router.add_get("/v1/discord/status", handle_status_disabled)
        return

    async def handle_authorize_url(request: web.Request) -> web.Response:
        """Step 1: the launcher asks where to send the player."""
        steam_id = (request.query.get("steamId") or "").strip()
        if not steam_id.isdigit():
            return web.json_response({"error": "bad_steam_id"}, status=400)

        # Their CS:GO Project username, as the launcher knows it. Optional,
        # because an older launcher does not send it -- those players get their
        # Steam name as before rather than no nickname at all.
        cs_name = (request.query.get("name") or "").strip()

        # 7 Oct 2026: the caller has to prove they are this player (see
        # "PROOF OF WHO IS ASKING" at the top of this file).
        refused = await _caller_proved(steam_id, (request.query.get("ticket") or "").strip())
        if refused is not None:
            return web.json_response({"ok": False, "error": refused[1]}, status=refused[0])

        _sweep_pending()
        # token_urlsafe, not a counter or a timestamp: `state` is what ties the
        # browser coming back to the player who started, so a guessable one
        # would let somebody attach their own Discord account to another
        # player's Steam id.
        state = secrets.token_urlsafe(24)
        while len(_pending) >= MAX_PENDING:
            _pending.pop(next(iter(_pending)), None)  # the oldest one
        _pending[state] = {"steam_id": steam_id, "cs_name": cs_name[:64], "created": time.time()}

        url = f"{DISCORD_API}/oauth2/authorize?" + urlencode({
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            # identify alone. It returns their id, username and avatar, which
            # is everything this needs -- asking for email or guild access
            # would show the player a scarier consent screen for data the
            # community never looks at.
            "scope": "identify",
            "state": state,
            "prompt": "consent",
        })
        return web.json_response({"url": url})

    async def handle_callback(request: web.Request) -> web.Response:
        """Step 3: Discord sends the player back here."""
        code = request.query.get("code") or ""
        state = request.query.get("state") or ""

        _sweep_pending()
        pending = _pending.pop(state, None)
        if not code or pending is None:
            # Also the "pressed back and refreshed" case, because state is
            # single use. Worth saying plainly rather than blaming them.
            return _page("That link has expired",
                         "Go back to the CS:GO Project launcher and press "
                         "Connect Discord again.", ok=False)

        try:
            session = aiohttp.ClientSession(timeout=HTTP_TIMEOUT)
            async with session:
                token_response = await session.post(
                    f"{DISCORD_API}/oauth2/token",
                    data={
                        "client_id": CLIENT_ID,
                        "client_secret": CLIENT_SECRET,
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": REDIRECT_URI,
                    },
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                if token_response.status != 200:
                    body = await token_response.text()
                    print(f"Discord token exchange failed ({token_response.status}): {body}")
                    return _page("Discord would not confirm that",
                                 "Something went wrong talking to Discord. Try "
                                 "again from the launcher.", ok=False)
                token = await token_response.json()

                me_response = await session.get(
                    f"{DISCORD_API}/users/@me",
                    headers={"Authorization": f"Bearer {token.get('access_token', '')}"},
                )
                if me_response.status != 200:
                    return _page("Discord would not say who you are",
                                 "Try again from the launcher.", ok=False)
                me = await me_response.json()
        except Exception as error:  # network, timeout, malformed JSON
            print(f"Discord OAuth callback error: {error!r}")
            return _page("Could not reach Discord",
                         "Try again from the launcher in a moment.", ok=False)

        discord_id = str(me.get("id") or "")
        if not discord_id.isdigit():
            return _page("Discord sent something unreadable",
                         "Try again from the launcher.", ok=False)

        username = me.get("username") or ""
        global_name = me.get("global_name") or ""

        # ONE DISCORD ACCOUNT PER STEAM ACCOUNT, and the other way round.
        # Without this, two Steam accounts pointing at one Discord id is a
        # silent way to share a rank, and the reverse leaves a stale row that
        # the status poll will happily report as linked.
        previous = _discord_id_for_steam(pending["steam_id"])
        if previous and previous != discord_id:
            stale = data["players"].get(previous)
            if stale is not None:
                stale["steam_id"] = None
                stale["steam_name"] = None
                stale["cs_name"] = None
                # 17 Dec 2026: the old record is not a proven link any more.
                stale["steam_link_verified"] = False

        player = get_player(int(discord_id))
        player["steam_id"] = pending["steam_id"]
        # Proven: the launcher is signed in to this Steam account and the
        # player approved on Discord. Supporter roles only follow these links.
        player["steam_link_verified"] = True
        player["discord_username"] = global_name or username
        if pending["cs_name"]:
            player["cs_name"] = pending["cs_name"]
        save_data(data)

        # Donator/Supporter role, if they have one - straight away rather than
        # at the next 10-minute sync (cogs/supporter_roles.py).
        try:
            from cogs.supporter_roles import request_refresh
            request_refresh(int(discord_id))
        except Exception as error:
            print(f"discord_link: could not ask for a supporter role refresh: {error!r}")

        # The nickname, which is the whole point of linking as far as the
        # server is concerned. Their CS:GO Project username where we have
        # one; Steam name where we do not.
        preferred = display_name_for(player)
        renamed = False
        in_server = False
        if preferred:
            await bot.wait_until_ready()
            for guild in bot.guilds:
                if guild.get_member(int(discord_id)) is not None:
                    in_server = True
                    if await apply_nickname(guild, int(discord_id), preferred):
                        renamed = True

        # Only claim a rename that happened. The server owner, and anyone
        # whose top role is above the bot's, cannot be renamed by a bot.
        if renamed:
            tail = f" You have been renamed to <b>{html.escape(preferred)}</b> in the Discord server."
        elif in_server:
            tail = (" Your Discord nickname could not be changed (the server owner, or a role"
                    " above the bot's), so set it yourself if you want your in-game name there.")
        else:
            tail = ""
        return _page("Discord connected",
                     f"Your Discord account is linked to CS:GO Project.{tail} "
                     "You can close this tab and go back to the launcher.")

    async def handle_status(request: web.Request) -> web.Response:
        """Step 4: whether the link landed. Asked by the community host for a
        launcher (11 Nov 2026: with the host's password once
        DISCORD_STATUS_TOKEN is set -- see "WHO MAY READ A LINK")."""
        if not status_allowed(request):
            return unauthorised()
        steam_id = (request.query.get("steamId") or "").strip()
        if not steam_id.isdigit():
            return web.json_response({"error": "bad_steam_id"}, status=400)

        return web.json_response(link_status(steam_id))

    # A player disconnects their Discord. Only the player can do that.
    async def handle_unlink(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)
        steam_id = str(body.get("steamId") or "").strip()
        if not steam_id.isdigit():
            return web.json_response({"ok": False, "error": "bad_steam_id"}, status=400)

        # 7 Oct 2026: only the player themselves can disconnect their Discord.
        refused = await _caller_proved(steam_id, str(body.get("ticket") or "").strip())
        if refused is not None:
            return web.json_response({"ok": False, "error": refused[1]}, status=refused[0])

        discord_id = _discord_id_for_steam(steam_id)
        player = data["players"].get(discord_id) if discord_id else None
        if player is None:
            # Nothing to clear is not a failure: the launcher asking twice, or
            # asking about a player who linked before any of this existed,
            # should not read as an error.
            return web.json_response({"ok": True, "changed": False})
        player["steam_id"] = None
        player["steam_name"] = None
        player["cs_name"] = None
        save_data(data)
        return web.json_response({"ok": True, "changed": True})

    app = get_app()
    app.router.add_get("/v1/discord/authorize-url", handle_authorize_url)
    app.router.add_get("/v1/discord/callback", handle_callback)
    app.router.add_get("/v1/discord/status", handle_status)
    app.router.add_post("/v1/discord/unlink", handle_unlink)
    print("Discord link flow registered: /v1/discord/authorize-url, /callback, /status, /unlink")
    if not REQUIRE_TICKET:
        print("  WARNING: DISCORD_LINK_REQUIRE_TICKET=0 - anyone who knows a Steam id can link or unlink it. "
              "Remove that line from .env once the host and launchers are updated.")
    print(f"  Redirect URI in use: {REDIRECT_URI}")
    print("  This must match the Discord developer portal EXACTLY, character for character.")
