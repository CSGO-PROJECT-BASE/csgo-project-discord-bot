"""
GET /v1/verify/status, the route the launcher backend asks whether a Steam
account was approved, and its password. NOT a cog: cogs/verification.py
registers the route. Split out of it on 19 Dec 2026.
"""
from __future__ import annotations

import os
import re
import secrets

from aiohttp import web

from storage import data, save_data
from webapp import bearer_ok
from cogs.verify_common import records

VERIFY_API_TOKEN = os.getenv("VERIFY_API_TOKEN")


# ---------------------------------------------------------------------------
# HTTP route for the launcher backend
# ---------------------------------------------------------------------------

def api_token() -> str:
    """The launcher backend's password. VERIFY_API_TOKEN in .env wins; if it
    isn't set, the bot makes a random one once and keeps it in data.json, so
    there is nothing to set up by hand. /cs verify apitoken shows it."""
    if VERIFY_API_TOKEN:
        return VERIFY_API_TOKEN
    token = data["verification"].get("api_token")
    if not token:
        token = secrets.token_urlsafe(32)
        data["verification"]["api_token"] = token
        save_data(data)
    return token


# The launcher asks whether a Steam account has been let in.
async def handle_status(request: web.Request) -> web.Response:
    if not bearer_ok(request, api_token()):
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    steam_id = (request.query.get("steamId") or "").strip()
    if not re.fullmatch(r"7656119\d{10}", steam_id):
        return web.json_response({"ok": False, "error": "bad_steam_id"}, status=400)
    best = None
    for uid, rec in records().items():
        if rec.get("steam_id") != steam_id:
            continue
        if rec.get("status") == "approved":
            return web.json_response({"ok": True, "approved": True, "status": "approved", "discordId": uid})
        best = best or (uid, rec.get("status"))
    web_rec = data["verification"].get("web", {}).get(steam_id)
    if web_rec and web_rec.get("status") == "approved":
        # 22 Dec 2026: checked on the website. No Discord account behind it.
        return web.json_response({"ok": True, "approved": True, "status": "approved", "discordId": "", "via": "web"})
    if best:
        return web.json_response({"ok": True, "approved": False, "status": best[1], "discordId": best[0]})
    if web_rec and web_rec.get("status"):
        status = "not_applied" if web_rec["status"] == "error" else web_rec["status"]
        return web.json_response({"ok": True, "approved": False, "status": status, "discordId": "", "via": "web"})
    return web.json_response({"ok": True, "approved": False, "status": "not_applied"})
