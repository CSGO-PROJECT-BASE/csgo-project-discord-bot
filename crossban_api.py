"""
Talking to CrossBan (crossban.heapy.xyz), the shared ban list (17 Oct 2026).

CrossBan is a list of Discord bans that many servers add to. Our bot:
  - adds every ban made in our server to it (cogs/crossban.py),
  - takes our ban off again when we unban someone,
  - looks people up in it when they apply to join (cogs/verification.py),
    when they join the server, and when staff run /cs crossban check.

There is no Discord code in this file on purpose, so it can be tested on its
own. It only sends requests and reads the answers.

HOW THE SITE WORKS (from https://crossban.heapy.xyz/docs and its
openapi.json, read on 17 Oct 2026)
  Every request carries   Authorization: Bearer <CROSSBAN_API_TOKEN>
  The token belongs to our server, not to a person. If it ever leaks, reset
  it in the CrossBan support server's token panel and put the new one in .env.

  GET    /api/bans/{discord_id}        every ban for that Discord account
  GET    /api/bans?steam_id={id64}     every ban that lists that Steam account
  POST   /api/bans                     add our ban
         {"discord_id": int, "reason": str (max 512) | null,
          "moderator_id": int | null, "steam_ids": [int] | null}
         201 = added, 409 = we already banned them
  PATCH  /api/bans/{discord_id}        change the Steam accounts on OUR ban
  DELETE /api/bans/{discord_id}        take OUR ban off (204), 404 if none
  A ban looks like: {"guild_id", "guild_name", "discord_id", "reason",
                     "moderator_id", "steam_ids", "banned_at"}
  Errors come back as {"detail": "..."}: 401 bad token, 403 our server is
  blocked, 422 bad input, 429 too many requests.

  IDs are sent as numbers, because that is what the site asks for.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime

import aiohttp

API_URL = (os.getenv("CROSSBAN_API_URL") or "https://crossban.heapy.xyz").rstrip("/")
API_TOKEN = (os.getenv("CROSSBAN_API_TOKEN") or "").strip()

TIMEOUT = aiohttp.ClientTimeout(total=15)
REASON_LIMIT = 512
# The site does not say how many requests a minute it allows. When it says
# "too many" (429) we wait and try again, up to this many times.
RATE_LIMIT_TRIES = 4
LONGEST_WAIT_SECONDS = 30


class CrossbanError(Exception):
    """CrossBan could not be asked, or said no. `status` is the HTTP code
    (0 when the site could not be reached at all)."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"CrossBan {status}: {detail}" if status else f"CrossBan: {detail}")
        self.status = status
        self.detail = detail


def is_set_up() -> bool:
    return bool(API_TOKEN)


def explain(error: Exception) -> str:
    """A plain sentence for staff about why CrossBan did not work."""
    if not isinstance(error, CrossbanError):
        return f"something went wrong ({error.__class__.__name__})"
    if error.status == 401:
        return "CrossBan says the token is wrong. Check CROSSBAN_API_TOKEN in .env on the bot host"
    if error.status == 403:
        return "CrossBan has blocked our server from using it. Ask in the CrossBan support server"
    if error.status == 429:
        return "CrossBan says we are sending too many requests. Try again in a few minutes"
    if error.status == 0:
        return f"CrossBan could not be reached ({error.detail})"
    return f"CrossBan gave an error ({error.status}: {error.detail})"


def _as_int(value) -> int | None:
    try:
        text = str(value).strip()
        return int(text) if text.isdigit() else None
    except (TypeError, ValueError):
        return None


def _detail(body) -> str:
    if isinstance(body, dict) and "detail" in body:
        detail = body["detail"]
        if isinstance(detail, list):
            # 422 gives a list of {"loc", "msg", "type"}
            return "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in detail)[:300]
        return str(detail)[:300]
    return str(body)[:300] if body else "no details given"


async def _request(method: str, path: str, *, params=None, body=None,
                   session: aiohttp.ClientSession | None = None):
    """Send one request. Returns (status, parsed body). Waits and tries again
    when the site says too many requests. Raises CrossbanError for a missing
    or bad token, a block, a server error, or no answer at all."""
    if not API_TOKEN:
        raise CrossbanError(0, "no CROSSBAN_API_TOKEN in .env")
    headers = {"Authorization": f"Bearer {API_TOKEN}", "Accept": "application/json"}
    own = session is None
    if own:
        session = aiohttp.ClientSession(timeout=TIMEOUT)
    try:
        for attempt in range(RATE_LIMIT_TRIES):
            try:
                async with session.request(method, API_URL + path, params=params,
                                           json=body, headers=headers) as resp:
                    status = resp.status
                    retry_after = resp.headers.get("Retry-After")
                    if status == 204:
                        parsed = None
                    else:
                        try:
                            parsed = await resp.json(content_type=None)
                        except Exception:  # noqa: BLE001 - not JSON (an error page)
                            parsed = (await resp.text(errors="replace"))[:300]
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                raise CrossbanError(0, error.__class__.__name__) from error

            if status == 429 and attempt + 1 < RATE_LIMIT_TRIES:
                try:
                    wait = float(retry_after) if retry_after else 2.0 * (attempt + 1)
                except ValueError:
                    wait = 2.0 * (attempt + 1)
                await asyncio.sleep(min(max(wait, 0.5), LONGEST_WAIT_SECONDS))
                continue
            if status in (401, 403, 429) or status >= 500:
                raise CrossbanError(status, _detail(parsed))
            return status, parsed
        raise CrossbanError(429, "too many requests")  # not reached
    finally:
        if own:
            await session.close()


def _ban_list(body) -> list:
    """The site answers lookups with a list of bans, an empty one for nobody.
    20 Dec 2026: anything else (a web page, an empty answer, a list of
    something else) is NO ANSWER. It used to count as "no bans", which would
    have let in people who are on the list."""
    if isinstance(body, list):
        bans = [b for b in body if isinstance(b, dict) and b.get("guild_id") and b.get("discord_id")]
        if bans or not body:
            return bans
    raise CrossbanError(0, "the answer was not a list of bans")


def _nobody_there(body) -> list:
    """A 404 from the site itself says why in "detail": no bans. A web page
    that says "not found" is something else answering in its place."""
    if isinstance(body, dict) and "detail" in body:
        return []
    raise CrossbanError(404, "the answer did not come from the ban list")


async def bans_for_discord(discord_id, *, session=None) -> list:
    did = _as_int(discord_id)
    if did is None:
        return []
    status, body = await _request("GET", f"/api/bans/{did}", session=session)
    if status == 404:
        return _nobody_there(body)
    if status != 200:
        raise CrossbanError(status, _detail(body))
    return _ban_list(body)


async def bans_for_steam(steam_id, *, session=None) -> list:
    sid = _as_int(steam_id)
    if sid is None:
        return []
    status, body = await _request("GET", "/api/bans", params={"steam_id": str(sid)}, session=session)
    if status == 404:
        return _nobody_there(body)
    if status != 200:
        raise CrossbanError(status, _detail(body))
    return _ban_list(body)


async def lookup(discord_id=None, steam_ids=(), *, session=None) -> list:
    """Every CrossBan ban for this Discord account and any of these Steam
    accounts, each listed once. Each ban gets a "matched_by" note saying what
    it was found by ("Discord account" and/or "Steam account 7656...")."""
    found: dict = {}

    def add(ban: dict, how: str) -> None:
        key = (str(ban.get("guild_id")), str(ban.get("discord_id")), str(ban.get("banned_at")))
        if key not in found:
            found[key] = dict(ban, matched_by=[how])
        elif how not in found[key]["matched_by"]:
            found[key]["matched_by"].append(how)

    if discord_id is not None:
        for ban in await bans_for_discord(discord_id, session=session):
            add(ban, "Discord account")
    seen = set()
    for steam_id in steam_ids or ():
        sid = _as_int(steam_id)
        if sid is None or sid in seen:
            continue
        seen.add(sid)
        for ban in await bans_for_steam(sid, session=session):
            add(ban, f"Steam account {sid}")
    return list(found.values())


def other_servers(bans: list, own_guild_id) -> list:
    """The bans made by other servers (ours are left out)."""
    own = str(own_guild_id) if own_guild_id is not None else None
    return [b for b in bans if own is None or str(b.get("guild_id")) != own]


async def add_ban(discord_id, *, reason: str | None = None, moderator_id=None,
                  steam_ids=(), session=None) -> str:
    """Put our ban on CrossBan. Returns "added", "updated" (we had already
    banned them, so only their Steam accounts were brought up to date) or
    "already" (we had already banned them and there was nothing to add)."""
    did = _as_int(discord_id)
    if did is None:
        raise CrossbanError(422, f"not a Discord ID: {discord_id!r}")
    steam = sorted({s for s in (_as_int(x) for x in steam_ids or ()) if s})
    payload = {
        "discord_id": did,
        "reason": (reason or "").strip()[:REASON_LIMIT] or None,
        "moderator_id": _as_int(moderator_id),
        "steam_ids": steam or None,
    }
    status, body = await _request("POST", "/api/bans", body=payload, session=session)
    if status in (200, 201):
        return "added"
    if status == 409:
        if not steam:
            return "already"
        status, body = await _request("PATCH", f"/api/bans/{did}", body={"steam_ids": steam}, session=session)
        if status == 200:
            return "updated"
    raise CrossbanError(status, _detail(body))


async def remove_ban(discord_id, *, session=None) -> str:
    """Take our ban off CrossBan. Returns "removed" or "not there"."""
    did = _as_int(discord_id)
    if did is None:
        return "not there"
    status, body = await _request("DELETE", f"/api/bans/{did}", session=session)
    if status in (200, 204):
        return "removed"
    if status == 404:
        return "not there"
    raise CrossbanError(status, _detail(body))


async def test_connection(*, session=None) -> None:
    """Raises CrossbanError if the token does not work. Looks up a Discord ID
    nobody has (1), which costs nothing."""
    await bans_for_discord(1, session=session)


def when(ban: dict) -> str:
    raw = ban.get("banned_at")
    if not raw:
        return "date not given"
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).strftime("%d %b %Y")
    except ValueError:
        return str(raw)[:10]


def describe(ban: dict, own_guild_id=None, limit: int = 160) -> str:
    """One line about one ban, for staff."""
    name = str(ban.get("guild_name") or "Unnamed server")
    if own_guild_id is not None and str(ban.get("guild_id")) == str(own_guild_id):
        name += " (this server)"
    reason = str(ban.get("reason") or "no reason given").replace("\n", " ").strip()
    if len(reason) > limit:
        reason = reason[: limit - 3] + "..."
    how = ban.get("matched_by")
    found_by = f", found by {' and '.join(how)}" if how else ""
    return f"**{name}**: {reason} ({when(ban)}{found_by})"
