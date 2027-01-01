"""
Invite codes for approved players: asking the launcher backend for one and
sending it. NOT a cog: InviteCodes is part of the Verification cog in
cogs/verification.py, whose notes at the top explain the backend's answers.
Split out of it on 19 Dec 2026.
"""
from __future__ import annotations

import os

import aiohttp

import botlog

from storage import data, save_data
from cogs.verify_common import COLOUR, records
from cogs.verify_results import HOW_WORDS

INVITE_API_URL = os.getenv("INVITE_API_URL")

INVITE_API_TOKEN = os.getenv("INVITE_API_TOKEN")


async def host_knows_check_state() -> bool:
    """True once the host says it understands "state" on the invite route
    (round 3: GET /v1/bot/features lists invite_check_state). Today's host
    answers 404 and makes a real code for a state, so it is never sent one."""
    import host_api
    return await host_api.has("invite_check_state") is True


def invite_state(invite: dict) -> str:
    """What a record's "invite" field says after an attempt."""
    if invite.get("code"):
        return "sent"
    if invite.get("already"):
        return "not_needed"
    return "needed"


def invite_lines(invite: dict, rec: dict, steam_id) -> list:
    """The invite part of the approval DM."""
    lines = []
    if invite.get("code"):
        lines.append(f"\nYour invite code: `{invite['code']}`")
    elif invite.get("already"):
        lines.append("\nYou already have a CS:GO Project account, so you don't need an invite code. "
                     "Just sign in to the launcher.")
    if steam_id:
        lines.append(
            f"\nWhen you sign in to the launcher, use the **same Steam account** you applied with "
            f"({rec.get('steam_name') or steam_id}). A different Steam account won't be accepted."
        )
        if not invite.get("code") and not invite.get("already"):
            lines.append("\nYour invite code is on its way. A staff member will send it to you shortly.")
    return lines


def needs_code_note(member, rec: dict, why: str) -> str:
    """The staff message for an approved player who still needs a code."""
    steam_id = rec.get("steam_id")
    if not steam_id:
        return (f"\U0001F3AB **Invite code:** {member.mention} was approved but has no Steam account on file, "
                "so the bot can't get their code. If they don't have a launcher account yet, "
                "make a code in the admin launcher and DM it to them.")
    return (f"\U0001F3AB **Invite code needed:** {member.mention} was approved, but the bot couldn't get their "
            f"code because {why}.\nSteam account: {rec.get('steam_name') or '?'} (`{steam_id}`)\n"
            "Run `/cs verify sendcode` for them once that's fixed, or make a code in the admin launcher and DM it.")


class InviteCodes:
    """The part of the Verification cog that gets and sends invite codes."""

    # ---- outside world ------------------------------------------------------------

    async def send_code(self, member) -> str:
        """Staff retry: fetch one approved member's code and DM it."""
        rec = records().get(str(member.id))
        if not rec or rec.get("status") != "approved":
            return f"{member.mention} isn't approved, so there's no code to send."
        if not rec.get("steam_id"):
            return (f"{member.mention} has no Steam account on file, so the bot can't get a code for them. "
                    "Make one in the admin launcher and DM it.")
        invite = await self.fetch_invite(member, rec)
        if invite.get("code"):
            how = await self.notify(member, f"Here's your CS:GO Project invite code: `{invite['code']}`\n\n"
                                            f"Use it with the Steam account you applied with "
                                            f"({rec.get('steam_name') or rec['steam_id']}).", COLOUR["approve"],
                                    kind="invite code")
            rec["invite"] = "sent"
            save_data(data)
            return f"Sent {member.mention} their code {HOW_WORDS[how]}."
        if invite.get("already"):
            await self.notify(member, "You already have a CS:GO Project account, so you don't need an invite code. "
                                      "Just sign in to the launcher.", COLOUR["approve"])
            rec["invite"] = "not_needed"
            save_data(data)
            return f"{member.mention} already has a launcher account, so they don't need a code. I've told them."
        return f"Still couldn't get a code: {invite.get('error')}."

    async def fetch_invite(self, member, rec) -> dict:
        """Ask the launcher backend for this player's invite code.

        Returns {"code": "..."}, {"already": True} (they already have a
        launcher account) or {"error": "why, in plain words"}. Never raises."""
        if not INVITE_API_URL:
            return {"error": "automatic invite codes aren't switched on (INVITE_API_URL isn't set on the bot host)"}
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        headers = {"Authorization": f"Bearer {INVITE_API_TOKEN}"} if INVITE_API_TOKEN else {}
        body = {"steamId": str(rec.get("steam_id") or ""), "discordId": str(member.id), "discordName": str(member)}
        if getattr(member, "steam_id", None):
            # 22 Dec 2026: a website check. The launcher lets these players skip the Discord link step.
            # Review 23 Dec 2026: no website code at all until the host has clearly said it
            # knows them (invite_via_web). A code without the website mark leaves the
            # player stuck behind the Discord screen for good. Their page says the code is
            # on its way, and it is asked for again when they look (verify_web.retry_code).
            import host_api
            if await host_api.has("invite_via_web") is not True:
                return {"error": "the host hasn't said yet that it knows website codes", "waiting": True}
            body["via"] = "web"
        try:
            async with self._http.post(INVITE_API_URL, json=body, headers=headers) as resp:
                status = resp.status
                try:
                    payload = await resp.json(content_type=None)
                except Exception:
                    payload = None
        except Exception:
            return {"error": "the launcher backend didn't answer"}
        payload = payload if isinstance(payload, dict) else {}
        if status == 401:
            return {"error": "the launcher backend refused the bot's password (check INVITE_API_TOKEN)"}
        if status == 404:
            return {"error": "the launcher backend doesn't have the invite route yet (update CsgoProjectHost.exe)"}
        if status not in (200, 201):
            return {"error": f"the launcher backend said: {payload.get('error') or status}"}
        if payload.get("alreadyPlayer"):
            return {"already": True}
        code = payload.get("code") or payload.get("inviteCode")
        if not code:
            return {"error": "the launcher backend answered without a code"}
        # Review 23 Dec 2026: a website player's code is only ever made with "via": "web".
        return {"code": str(code), "via_web": True} if body.get("via") == "web" else {"code": str(code)}

    async def tell_host_state(self, steam_id: str, member, state: str, retry_at: float = 0) -> None:
        """22 Dec 2026: tell the host where a check is up to ("checking",
        "staff", "fix" or "denied" with retryAt), so the launcher's sign-up
        screen can show it. No code is asked for. Best effort: a host that
        does not answer, or is too old to know "state", changes nothing."""
        if not INVITE_API_URL or not steam_id or state not in ("checking", "staff", "fix", "denied"):
            return
        if not await host_knows_check_state():
            # Review 23 Dec 2026: today's host does not know "state" and makes a
            # real invite code instead. Nothing is sent until the host is new.
            return
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        headers = {"Authorization": f"Bearer {INVITE_API_TOKEN}"} if INVITE_API_TOKEN else {}
        body = {"steamId": str(steam_id), "discordId": str(getattr(member, "id", "") or ""),
                "discordName": str(member) if member is not None else "", "state": state}
        if state == "denied":
            body["retryAt"] = int(retry_at or 0)
        try:
            async with self._http.post(INVITE_API_URL, json=body, headers=headers) as resp:
                if resp.status not in (200, 201):
                    botlog.decision("verification", f"the host did not take the check state {state} "
                                                    f"for {steam_id}: {resp.status}")
        except Exception as error:  # noqa: BLE001 - only a hint for the sign-up screen
            botlog.swallowed("verification: telling the host the check state", error)
