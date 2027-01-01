"""
The bot's way of asking the community host to do something (14 Nov 2026).

Used for identity token resets (cogs/identity_resets.py) and giveaway payouts
(cogs/giveaways.py). Both are routes under /v1/bot/ on the host, guarded by
the bot's invite password, the same as the ban list (cogs/host_bans.py).

WHAT IT NEEDS IN .env
  Nothing new if HOST_BANS_URL is already set: the address is worked out from
  it (http://<host>:3100/v1/bot/bans -> http://<host>:3100/v1/bot). It can be
  set on its own with
    HOST_BOT_URL     http://<host>:3100/v1/bot
  The password is HOST_BOT_TOKEN, else HOST_BANS_TOKEN, else INVITE_API_TOKEN
  (the same one the invite codes already use).
"""
from __future__ import annotations

import os

import aiohttp

import botlog


def _base_url() -> str:
    own = (os.getenv("HOST_BOT_URL") or "").strip().rstrip("/")
    if own:
        return own
    bans = (os.getenv("HOST_BANS_URL") or "").strip().rstrip("/")
    if bans.endswith("/bans"):
        return bans[: -len("/bans")]
    return ""


BASE_URL = _base_url()
TOKEN = (os.getenv("HOST_BOT_TOKEN") or os.getenv("HOST_BANS_TOKEN") or os.getenv("INVITE_API_TOKEN") or "").strip()
TIMEOUT = aiohttp.ClientTimeout(total=20)
NOT_SET_UP = ("The bot doesn't know the host's address. Set HOST_BOT_URL (or HOST_BANS_URL) "
              "and INVITE_API_TOKEN in the bot's .env.")

_session: aiohttp.ClientSession | None = None


def configured() -> bool:
    return bool(BASE_URL and TOKEN)


def _http() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=TIMEOUT)
    return _session


async def close() -> None:
    if _session is not None and not _session.closed:
        await _session.close()


NOT_ON_HOST_YET = "The host doesn't know this yet. Put the new CsgoProjectHost.exe on the VPS."


REFUSED_409 = "The host said no for good (409): "


def _route_unknown(answer: dict) -> bool:
    """A 404 that means "this host has no such route": no body, or today's host's
    {"error": "not_found"} with nothing else. A 404 that says more (for example
    "No launcher account") is a real answer, not an old host."""
    if not answer:
        return True
    words = str(answer.get("error") or "").strip().lower().replace(" ", "_")
    return set(answer) <= {"error", "ok"} and words == "not_found"


async def call(method: str, path: str, payload: dict | None = None, quiet: bool = False):
    """Ask the host. Returns (ok, answer, problem):
      ok       True when the host answered 200 with "ok": true
      answer   the host's JSON (a dict), or {} when there was none
      problem  words for staff when ok is False, else ""
    quiet=True leaves the log alone: for checks that run every few seconds
    and log for themselves only when the answer changes.
    Never raises."""
    if not configured():
        return False, {}, NOT_SET_UP
    url = f"{BASE_URL}/{path.lstrip('/')}"
    headers = {"Authorization": f"Bearer {TOKEN}"}
    try:
        async with _http().request(method, url, json=payload, headers=headers) as response:
            try:
                answer = await response.json(content_type=None)
            except Exception:  # noqa: BLE001
                answer = {}
            if not isinstance(answer, dict):
                answer = {}
            if response.status == 200 and answer.get("ok", True) is not False:
                return True, answer, ""
            if response.status == 401:
                problem = "The host refused the bot's password (INVITE_API_TOKEN does not match the host)."
            elif response.status == 404 and _route_unknown(answer):
                problem = NOT_ON_HOST_YET
            elif response.status == 409:
                # Round 3: a refusal that is final (POST web-verified with a code that isn't theirs).
                problem = REFUSED_409 + str(answer.get("error") or "")
            else:
                problem = str(answer.get("error") or f"The host answered {response.status}.")
            if not quiet:
                botlog.decision("host_api", f"{method} {path}: {response.status} {problem}")
            return False, answer, problem
    except Exception as error:  # noqa: BLE001
        if not quiet:
            botlog.swallowed(f"host_api {method} {path}", error)
        return False, {}, "Couldn't reach the host just now. Try again in a minute."


# Round 3 (23 Dec 2026): what this host can do. GET /v1/bot/features answers
# {"ok": true, "features": ["invite_check_state", "invite_via_web", "messages_unread", "player_names"]}.
# Only a CLEAR answer is kept (10 minutes): that list, or a real "not found"
# from an older host (then nothing new is sent). A host that is down, slow or
# says something else is "don't know yet" and is asked again next time
# (review 23 Dec 2026: one missed answer must never count as "old host").
_features = {"at": 0.0, "set": frozenset()}
FEATURES_KEEP_SECONDS = 600


async def features():
    """The host's feature list, or None while it is not known."""
    import time as _time
    if _features["at"] and _time.time() - _features["at"] < FEATURES_KEEP_SECONDS:
        return _features["set"]
    ok, answer, problem = await call("GET", "features", quiet=True)
    listed = answer.get("features") if ok and isinstance(answer, dict) else None
    if isinstance(listed, list):
        found = frozenset(str(f) for f in listed if isinstance(f, str))
    elif not ok and problem == NOT_ON_HOST_YET:
        found = frozenset()
    else:
        return None
    _features.update(at=_time.time(), set=found)
    return found


async def has(feature: str):
    """True or False once the host has clearly said; None while it is not known."""
    found = await features()
    return None if found is None else feature in found
