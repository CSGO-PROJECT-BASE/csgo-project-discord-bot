"""
Talking to the website for reviews: sending one to its database API and
reading the review score. NOT a cog. cogs/ban_appeals.py uses the same calls.
Split out of cogs/feedback.py on 19 Dec 2026.
"""
from __future__ import annotations

import os
import time
from typing import Optional

import aiohttp

import botlog

API_URL = os.getenv("DB_API_URL", "").strip().rstrip("/")

API_TOKEN = os.getenv("SUPPORTER_API_TOKEN", "").strip()

SUMMARY_URL = os.getenv("REVIEWS_SUMMARY_URL", "https://example.com/api/reviews/summary").strip()

HTTP_TIMEOUT = aiohttp.ClientTimeout(total=15)


def api_ready() -> bool:
    return bool(API_URL and API_TOKEN)


# ---------------------------------------------------------------------------
# Talking to the website
# ---------------------------------------------------------------------------

class ApiError(Exception):
    pass


_session: Optional[aiohttp.ClientSession] = None


def _http() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=HTTP_TIMEOUT)
    return _session


async def close_http():
    global _session
    if _session is not None and not _session.closed:
        await _session.close()
    _session = None


async def call_api(method: str, *args):
    """One call to the website's database API (POST /bot/rpc)."""
    if not api_ready():
        raise ApiError("DB_API_URL and SUPPORTER_API_TOKEN are not in the bot's .env")
    try:
        async with _http().post(
            f"{API_URL}/bot/rpc",
            json={"method": method, "args": list(args)},
            headers={"Authorization": f"Bearer {API_TOKEN}"},
        ) as response:
            try:
                body = await response.json(content_type=None)
            except Exception:  # noqa: BLE001
                body = None
            if response.status == 200:
                return (body or {}).get("result")
            reason = (body or {}).get("error") if isinstance(body, dict) else None
            if reason == "migration_needed":
                raise ApiError("the website database needs sql/migrations/reviews.sql run on it")
            if reason == "not_allowed":
                raise ApiError("the database API on the VPS is older than the bot: copy the new server files to it")
            if response.status == 401:
                raise ApiError("the database API refused the token (SUPPORTER_API_TOKEN must equal BOT_API_TOKEN)")
            raise ApiError(f"the database API answered {response.status} ({reason or 'no detail'})")
    except ApiError:
        raise
    except Exception as error:  # noqa: BLE001
        raise ApiError(f"could not reach the database API at {API_URL}: {error!r}")


async def fetch_summary() -> Optional[dict]:
    if not SUMMARY_URL:
        return None
    try:
        async with _http().get(SUMMARY_URL, params={"t": str(int(time.time()) // 60)}) as response:
            if response.status != 200:
                botlog.event(f"Feedback: the website answered {response.status} for the review score")
                return None
            body = await response.json(content_type=None)
            return body if isinstance(body, dict) else None
    except Exception as error:  # noqa: BLE001
        botlog.swallowed("feedback: reading the review score from the website", error)
        return None
