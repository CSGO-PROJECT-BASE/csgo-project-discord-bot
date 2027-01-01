"""
The host feed (added 4 October 2026).

One small helper shared by cogs/live_info.py and cogs/league.py. It asks the
host (the backend on the VPS) for GET /v1/stats/bot_feed, which answers with
everything the bot shows by itself:

  now                 players online, searching, in a match, servers in use,
                      and the league teams searching right now
  teams               every league team: name, tag, members, and the weekly
                      hours its managers painted in the launcher (UTC)
  teamsKnown          False when the host could not read the team tables, so
                      nobody mistakes a hiccup for "every team disbanded"
  yesterday           peak players, different players, matches, new players
                      and the five best unboxes
  hoursMondayFirstUk  usual players online for each hour of the week
  countries           Steam id -> two-letter country, for the region roles
  pings               Steam id -> usual ping (ms) to our game servers, last
                      30 days; a low one proves Europe (region roles)

The answer is kept for 50 seconds, so several parts of the bot asking in the
same minute cost the host one request.

NOT a commands.Cog and it has no setup_cog: it is only imported.

WHAT IT NEEDS IN .env
  STATS_TOKEN          the token in csgo_project_stats.cfg next to the
                       host (the same one the 9am staff summary uses)
  STATUS_BACKEND_URL   optional; defaults to ELO_API_BASE, then the VPS
"""
from __future__ import annotations

import os
import time

import aiohttp

import botlog

BACKEND_URL = os.getenv(
    "STATUS_BACKEND_URL",
    os.getenv("ELO_API_BASE", "http://127.0.0.1:3100"),
).rstrip("/")
STATS_TOKEN = os.getenv("STATS_TOKEN", "").strip()
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=15)
KEEP_SECONDS = 50

_session: aiohttp.ClientSession | None = None
_cached: dict | None = None
_cached_at = 0.0
# Why the last request failed, in plain words, for the status commands.
last_problem = ""


def configured() -> bool:
    return bool(STATS_TOKEN)


def _http() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=HTTP_TIMEOUT)
    return _session


async def close() -> None:
    global _session
    if _session is not None and not _session.closed:
        await _session.close()
    _session = None


async def get_feed(fresh: bool = False) -> dict | None:
    """The host's answer, or None when it cannot be had right now. A None
    always means "do nothing this time", never "everything is empty"."""
    global _cached, _cached_at, last_problem
    if not STATS_TOKEN:
        last_problem = "STATS_TOKEN is not set in the bot's .env"
        return None
    now = time.time()
    if not fresh and _cached is not None and now - _cached_at < KEEP_SECONDS:
        return _cached
    try:
        async with _http().get(BACKEND_URL + "/v1/stats/bot_feed", params={"token": STATS_TOKEN}) as response:
            if response.status == 404:
                last_problem = ("the host does not have the bot feed yet (it needs the 4 October 2026 host build), "
                                "or STATS_TOKEN is wrong")
                return None
            if response.status != 200:
                last_problem = f"the host answered with status {response.status}"
                return None
            body = await response.json(content_type=None)
    except Exception as error:  # noqa: BLE001
        last_problem = f"could not reach the host ({error.__class__.__name__})"
        botlog.swallowed("host feed: asking the host", error)
        return None
    if not isinstance(body, dict) or body.get("ok") is not True:
        last_problem = "the host answered, but not with the feed"
        return None
    last_problem = ""
    _cached, _cached_at = body, now
    return body
