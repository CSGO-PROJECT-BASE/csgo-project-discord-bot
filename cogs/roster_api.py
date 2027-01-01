"""
Small internal HTTP API so the website (a separate Node/Express process, not
part of this bot) can build its Team page: everyone who currently holds the
Owner role or the Moderators role (storage.py's OWNER_ROLE_ID /
MODERATOR_ROLE_ID), with live Discord name/avatar/online-status for each.

Role-based rather than a fixed list of member IDs on purpose - promote
someone to the role in Discord and they show up on the website automatically,
demote them and they disappear, with nothing to maintain on the website side
at all (see server/lib/discordWidget.js).

Why this exists instead of just using Discord's own "server widget" JSON
endpoint: that public endpoint only ever lists members who are BOTH online
AND in a channel visible to the widget - anyone offline (or just not in a
widget-visible channel) silently doesn't appear at all, rather than showing
as offline. This talks to the bot's own gateway connection instead, which
sees real presence for every member in the guild the bot is in (requires
the Presence intent - see bot.py's `intents.presences = True`, and the
Privileged Gateway Intent toggle in the Discord Developer Portal).

Requires a bearer token (ROSTER_API_TOKEN in .env), compared in constant
time since this may be reachable from the public internet if the bot runs on
a remote host (e.g. bot-hosting.cloud) rather than the same machine as the
website - the token is the only thing gating access in that case, not the
network itself.

NOTE ON THE SERVER: this used to open its own aiohttp server on SERVER_PORT.
The host now exposes only one port and the bot serves more than one HTTP
feature on it, so the actual listener lives in webapp.py and every feature
(this roster, the Discord link bridge) registers its routes there. Binding
(ROSTER_API_HOST / SERVER_PORT / ROSTER_API_PORT) moved to webapp.py too;
set ROSTER_API_HOST=0.0.0.0 there for a bot-hosted-remotely-from-the-website
setup, exactly as before.
"""
import hmac
import os

from aiohttp import web

from storage import OWNER_ROLE_ID, MODERATOR_ROLE_ID
from webapp import get_app, bearer_ok

TOKEN = os.getenv("ROSTER_API_TOKEN")

# Order here is the display order on the website - Owner first, then
# Moderators, matching how the site showed them before this change.
ROLE_GROUPS = [
    ("Owner", OWNER_ROLE_ID),
    ("Moderators", MODERATOR_ROLE_ID),
]


def _is_online(status) -> bool:
    # online/idle/dnd all read as "online" for the website's simple
    # online/offline badge - only actually offline (or invisible, which
    # looks identical to offline from anyone else's perspective) is not.
    return str(status) in ("online", "idle", "dnd")


def _find_role(bot, role_id):
    for guild in bot.guilds:
        role = guild.get_role(role_id)
        if role:
            return role
    return None


def public_rules(th, reapply_hours) -> dict:
    """What a player needs to get in, for the website's pages (24 Dec 2026): the same facts
    as the verification panel (verify_commands.requirement_lines), read each time, so a change
    with /cs verify settings shows by itself. Only what the panel tells everyone, and how long
    a player who was turned down waits. Never add the cheater check's limits or what goes to a
    moderator: that would help cheaters."""
    return {
        "rank": {
            "premier": th.premier_min,
            "faceitLevel": th.faceit_min_level,
            "fastcup": th.fastcup_min,
            "esplay": th.esplay_min,
        } if th.rank_on else None,
        "hours": round(th.min_hours) if th.hours_on else None,
        "reapplyHours": round(float(reapply_hours)),
    }


# Adds the web address that gives the website the staff list.
async def setup_cog(bot):
    if not TOKEN:
        print(
            "ROSTER_API_TOKEN not set in .env - roster API disabled "
            "(the website's Team page will show no online status until this is set)."
        )
        return

    # The website asks for the staff list. Somebody with two roles is shown
    # once, under the highest.
    async def handle_roster(request: web.Request) -> web.Response:
        if not bearer_ok(request, TOKEN):
            return web.json_response({"error": "unauthorized"}, status=401)

        await bot.wait_until_ready()

        # Someone holding both roles (e.g. an owner who's also a moderator)
        # only shows up under the first group they match - ROLE_GROUPS'
        # order (Owner, then Moderators) is what decides which one wins,
        # not anything about the roles themselves.
        already_placed = set()
        groups = []
        for group_name, role_id in ROLE_GROUPS:
            role = _find_role(bot, role_id)
            members = [] if role is None else role.members
            group_members = []
            for member in members:
                if member.id in already_placed:
                    continue
                already_placed.add(member.id)
                group_members.append({
                    "discordId": str(member.id),
                    "username": member.display_name,
                    "avatarUrl": member.display_avatar.url,
                    "online": _is_online(member.status),
                })
            groups.append({"name": group_name, "members": group_members})

        return web.json_response({"groups": groups})

    async def handle_join_rules(request: web.Request) -> web.Response:
        if not bearer_ok(request, TOKEN):
            return web.json_response({"error": "unauthorized"}, status=401)
        from cogs.verify_common import thresholds, vconf  # here, so this file still loads on its own
        return web.json_response(public_rules(thresholds(), vconf()["reapply_hours"]))

    # Register on the shared server (webapp.py). It is started once, after all
    # cogs have registered, by bot.py's setup_hook.
    get_app().router.add_get("/roster", handle_roster)
    get_app().router.add_get("/join-rules", handle_join_rules)
    print("Roster API routes registered: GET /roster, GET /join-rules")
