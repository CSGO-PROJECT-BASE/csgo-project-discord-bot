"""10 Nov 2026: the rank helper call has its own longer wait (about 40
seconds) than the other verification sources (15 seconds). The helper answers
one player at a time and can take about 13.5 seconds each, so the second of
two applicants used to time out and go to a mod.

The waits are shrunk here so the test runs in a second: a helper that is
slower than the general wait but inside its own wait must still count."""
import asyncio
import os
import sys

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cogs import verify_sources as vs  # noqa: E402

# Kept now: another test file swaps asyncio.sleep for a no-wait copy.
_real_sleep = asyncio.sleep

SID = "76561198000000078"


def test_rank_helper_wait_is_about_40_seconds_and_only_for_it():
    assert vs.RANK_HELPER_TIMEOUT.total >= 40
    assert vs.HTTP_TIMEOUT.total == 15


def _run(helper_delay, general_wait, helper_wait):
    async def go():
        app = web.Application()

        async def profile(req):
            await _real_sleep(helper_delay)
            return web.json_response({"ok": True, "premier": 9100, "medals": []})
        app.router.add_get("/helper/v1/profile", profile)
        server = TestServer(app)
        await server.start_server()
        base = str(server.make_url("")).rstrip("/")
        saved = (vs.RANK_HELPER_URL, vs.RANK_HELPER_TOKEN, vs.RANK_HELPER_TIMEOUT)
        vs.RANK_HELPER_URL, vs.RANK_HELPER_TOKEN = base + "/helper", None
        vs.RANK_HELPER_TIMEOUT = aiohttp.ClientTimeout(total=helper_wait)
        try:
            ev = vs.Evidence(steam_id=SID)
            # The same kind of session gather_evidence makes, with the general wait.
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=general_wait)) as session:
                await vs.check_valve_gc(session, ev)
            return ev
        finally:
            vs.RANK_HELPER_URL, vs.RANK_HELPER_TOKEN, vs.RANK_HELPER_TIMEOUT = saved
            await server.close()
    return asyncio.run(go())


def test_slow_helper_inside_its_own_wait_still_counts():
    # Slower than the general wait (0.3 s), inside the helper's own wait (3 s).
    ev = _run(helper_delay=0.8, general_wait=0.3, helper_wait=3)
    assert ev.sources[vs.VALVE_SOURCE] == "ok"
    assert ev.premier_current == 9100


def test_helper_past_its_own_wait_is_still_a_timeout():
    ev = _run(helper_delay=1.0, general_wait=5, helper_wait=0.3)
    assert ev.sources[vs.VALVE_SOURCE].startswith("error (")
    assert ev.premier_current is None
