"""
VPS -> bot Discord link bridge.

WHERE THIS FITS
The Steam<->Discord link is created by the launcher's "Connect Discord" button,
which talks to the VPS: GET /v1/discord/authorize-url mints a Discord OAuth URL,
the player authorises in their browser, and the VPS's OAuth callback writes the
pairing into its player_discord table. The launcher then polls the VPS's
GET /v1/discord/status. All of that lives on the VPS, NOT here.

The one thing the VPS cannot do is set a member's nickname in the Discord
server - only this bot can (it holds the gateway connection and the Manage
Nicknames permission, and its role sits above the members it renames). So after
the VPS records a link or an unlink, it calls the two endpoints below and the
bot does its half: mirror the pairing into data.json (so /cs profile,
/cs leaderboard and the 30-minute Steam-name sync all keep working) and rename
the member to their Steam name. This is exactly what /cs link already does -
just triggered from the launcher instead of a slash command.

AUTH
A shared bearer token (DISCORD_BRIDGE_TOKEN in .env) gates both endpoints,
compared in constant time (webapp.bearer_ok). Without it the routes are not
registered at all and the launcher link flow simply won't reach the bot - the
same fail-closed stance roster_api takes with ROSTER_API_TOKEN. Use a random
value and give the VPS the same string; the VPS sends it as
`Authorization: Bearer <DISCORD_BRIDGE_TOKEN>`.

CONTRACT  (both POST, JSON body, Bearer auth; served on the shared SERVER_PORT)

  POST /v1/discord/linked
      {
        "steamId":         "7656119...",     (required)
        "discordId":       "123456789012",   (required, snowflake as string)
        "discordUsername": "SomeName",        (optional, informational)
        "steamName":       "In-Game Name"     (optional; bot looks it up if absent
                                               and STEAM_API_KEY is set)
      }
      -> data["players"][discordId] = {steam_id, steam_name}, nickname applied.
         200 {"ok": true, "nicknameApplied": bool}

  POST /v1/discord/unlinked
      { "discordId": "123..." }   OR   { "steamId": "7656119..." }
      -> clears that player's Steam link (and lets their nickname fall back
         naturally; the bot does not force-reset an existing nick).
         200 {"ok": true, "changed": true}
      A player the bot has never seen is a no-op, not an error:
         200 {"ok": true, "changed": false}
    so the VPS can fire this without special-casing links made before the
    bridge existed or via /cs link on a since-reset store.

Both return 401 on a bad/absent token and 400 on malformed input.
"""
import os

from aiohttp import web

from storage import data, save_data, get_player, discord_id_for_steam
from webapp import get_app, bearer_ok
# Reuse the exact nickname + Steam-name logic /cs link uses, so a launcher
# link and a slash-command link behave identically.
from cogs.profiles import apply_nickname, fetch_steam_names

TOKEN = os.getenv("DISCORD_BRIDGE_TOKEN")


# Reverse lookup: which Discord id (if any) is linked to this SteamID64. One
# copy in storage.py, shared with cogs/discord_link.py.
_discord_id_for_steam = discord_id_for_steam


# Adds the web addresses the host calls when a player links or unlinks Discord.
async def setup_cog(bot):
    if not TOKEN:
        print(
            "DISCORD_BRIDGE_TOKEN not set in .env - Discord link bridge disabled "
            "(the launcher's Connect button won't be able to sync links or "
            "nicknames to this bot)."
        )
        return

    # The host says a player linked their Discord: saves it and gives the roles.
    async def handle_linked(request: web.Request) -> web.Response:
        if not bearer_ok(request, TOKEN):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)

        steam_id = str(body.get("steamId") or "").strip()
        discord_id = str(body.get("discordId") or "").strip()
        steam_name = body.get("steamName") or None
        if not steam_id or not discord_id.isdigit():
            return web.json_response({"ok": False, "error": "missing_fields"}, status=400)

        await bot.wait_until_ready()

        # If the VPS didn't hand us a Steam persona name, look it up the same
        # way /cs link does so the nickname can still be set. Needs STEAM_API_KEY;
        # without it fetch_steam_names returns {} and we just store the link.
        if not steam_name:
            names = await fetch_steam_names([steam_id])
            steam_name = names.get(steam_id)

        player = get_player(int(discord_id))
        player["steam_id"] = steam_id
        # Pushed by the VPS with its bearer token after its own OAuth check, so
        # it counts as a proven link (cogs/supporter_roles.py trusts only these).
        player["steam_link_verified"] = True
        if steam_name:
            player["steam_name"] = steam_name
        save_data(data)

        applied = False
        if steam_name:
            for guild in bot.guilds:
                if guild.get_member(int(discord_id)) is not None:
                    await apply_nickname(guild, int(discord_id), steam_name)
                    applied = True

        return web.json_response({"ok": True, "nicknameApplied": applied})

    # The host says a player unlinked their Discord: takes the roles away.
    async def handle_unlinked(request: web.Request) -> web.Response:
        if not bearer_ok(request, TOKEN):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)

        discord_id = str(body.get("discordId") or "").strip()
        steam_id = str(body.get("steamId") or "").strip()
        if not discord_id and steam_id:
            discord_id = _discord_id_for_steam(steam_id) or ""

        # Operate only on a record that already exists - do NOT use get_player()
        # here, as it would create an empty phantom record for a Discord id the
        # bot has never linked. Unknown player == nothing to clear == no-op.
        player = data["players"].get(discord_id) if discord_id else None
        if player is None:
            return web.json_response({"ok": True, "changed": False})

        player["steam_id"] = None
        player["steam_name"] = None
        save_data(data)
        return web.json_response({"ok": True, "changed": True})

    app = get_app()
    app.router.add_post("/v1/discord/linked", handle_linked)
    app.router.add_post("/v1/discord/unlinked", handle_unlinked)
    print("Discord link bridge routes registered: POST /v1/discord/linked, POST /v1/discord/unlinked")
