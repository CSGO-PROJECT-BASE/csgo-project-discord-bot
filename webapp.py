"""
Shared aiohttp HTTP server for the bot.

The host panel (bot-hosting.cloud) exposes ONE TCP port for this deployment
(SERVER_PORT), so every HTTP feature the bot serves has to share a single
aiohttp Application on that one port:

  - the website's Team-page roster            -> cogs/roster_api.py
  - the launcher/VPS Discord link bridge       -> cogs/discord_bridge.py

Each of those used to (or would) open its own web.Application + TCPSite; a
second bind on the same port fails with "address already in use". This module
is the one server they both attach routes to instead.

HOW IT'S USED
  From a cog's setup_cog(), register routes on the shared app:

      from webapp import get_app, bearer_ok
      get_app().router.add_get("/roster", handle_roster)

  The server is started ONCE, after every cog has registered its routes, by
  bot.py's setup_hook calling `await webapp.start()`. Starting is deferred to
  the end of setup_hook on purpose: aiohttp freezes an app's router when its
  AppRunner is set up, so a route added by a later cog after an earlier cog had
  already started the server would raise. Register in the cogs, start once at
  the end.
"""
import hmac
import os

from aiohttp import web

# Interface + port the shared server binds.
#
# The website and the VPS both reach the bot over the network, so for anything
# other than a same-machine setup this MUST bind 0.0.0.0 -- set
# ROSTER_API_HOST=0.0.0.0 in .env (the name is kept for backwards compatibility
# with the existing roster setup; it governs the whole shared server now).
#
# SERVER_PORT is injected by the hosting panel as the single exposed port and
# takes priority so this always matches what the panel actually published.
# ROSTER_API_PORT (default 8081) only matters when running locally with no panel.
HOST = os.getenv("ROSTER_API_HOST", "127.0.0.1")
PORT = int(os.getenv("SERVER_PORT") or os.getenv("ROSTER_API_PORT", "8081"))

_app: web.Application | None = None
_runner: web.AppRunner | None = None
_started = False


def get_app() -> web.Application:
    """The single shared application. Add routes to it from any cog's
    setup_cog(), before start() runs."""
    global _app
    if _app is None:
        _app = web.Application()
    return _app


def bearer_ok(request: web.Request, token: str) -> bool:
    """Constant-time check of an `Authorization: Bearer <token>` header.

    Compared as bytes, not str: hmac.compare_digest raises TypeError on
    non-ASCII str, which a request carrying arbitrary bytes in the
    Authorization header (e.g. an automated scanner hitting the exposed port)
    would trigger -- turning a routine bad-auth 401 into an unhandled 500.
    Encoding sidesteps that. Returns False when no token is configured."""
    if not token:
        return False
    auth = request.headers.get("Authorization", "")
    return hmac.compare_digest(
        auth.encode("utf-8", "surrogateescape"),
        f"Bearer {token}".encode(),
    )


async def start() -> None:
    """Start the shared server once. No-op if nothing registered any routes
    (keeps the old 'no token -> no server' behaviour) or if already started."""
    global _runner, _started
    if _started:
        return
    app = get_app()
    if not list(app.router.routes()):
        return
    _started = True
    _runner = web.AppRunner(app)
    await _runner.setup()
    site = web.TCPSite(_runner, HOST, PORT)
    await site.start()
    paths = sorted({
        r.resource.canonical
        for r in app.router.routes()
        if r.resource is not None
    })
    print(f"HTTP server listening on http://{HOST}:{PORT} - routes: {', '.join(paths)}")
