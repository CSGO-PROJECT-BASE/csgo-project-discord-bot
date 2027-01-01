"""
Small internal HTTP API so the website (a separate Node/Express process, not
part of this bot - see server/lib/discordDonationNotifier.js and
server/routes/donations.js in csgo-project-website) can post the
donation thank-you message into Discord, the same way cogs/roster_api.py
already lets it read the Team page's roster.

WHY THE BOT DOES THE POSTING (not a plain Discord webhook URL): keeps every
message this server posts going through one place, and means the channel can
be changed by editing DONATIONS_CHANNEL_ID here and restarting, without the
website needing a new secret every time.

The website renders the actual thank-you text itself (its own configurable
template - server/data/donations-config.json) and sends only the finished
string; this endpoint's only job is authenticating the request and relaying
that string into DONATIONS_CHANNEL_ID as an embed. No donation/payment logic,
no database, nothing Square-related lives here at all - if Discord is down or
this call fails, the website has already recorded the donation as paid and
just retries this a few times in the background (see
discordDonationNotifier.js) - a failure here can never affect whether a
donation is considered paid.

AUTH
A shared bearer token (DONATIONS_API_TOKEN in .env) gates this endpoint,
compared in constant time (webapp.bearer_ok) - same fail-closed stance
roster_api/discord_bridge already take with their own tokens. Without it the
route is not registered at all.

CONTRACT  (POST, JSON body, Bearer auth; served on the shared SERVER_PORT)

  POST /v1/donations/thanks
      { "message": "Someone just donated £10 towards running CS:GO Project. Thank you!" }
      -> posts an embed with that text into DONATIONS_CHANNEL_ID.
         200 {"ok": true}
         401 {"ok": false, "error": "unauthorized"}          bad/missing token
         400 {"ok": false, "error": "bad_json"}               malformed body
         400 {"ok": false, "error": "missing_message"}        empty/oversized message
         503 {"ok": false, "error": "channel_unavailable"}    bot isn't in/can't see the
                                                                channel (transient - the
                                                                website retries this)
"""
import os

import discord
from aiohttp import web

from webapp import get_app, bearer_ok

TOKEN = os.getenv("DONATIONS_API_TOKEN")

# The CS:GO Project server's donations channel - hardcoded the same way
# storage.py hardcodes OWNER_ROLE_ID/MODERATOR_ROLE_ID, rather than read from
# .env, since it's a fixed piece of this guild's own structure, not a secret
# or something that varies per deployment.
DONATIONS_CHANNEL_ID = int(os.getenv("DONATIONS_CHANNEL_ID") or 100000000000000005)  # put your own ID in .env

# Discord's own hard limit on a single message/embed description.
MAX_MESSAGE_LENGTH = 2000


# Adds the web address that thanks a new supporter.
async def setup_cog(bot):
    if not TOKEN:
        print(
            "DONATIONS_API_TOKEN not set in .env - donations thank-you API disabled "
            "(the website will keep recording donations correctly, it just won't be "
            "able to post the thank-you message into Discord)."
        )
        return

    # Somebody gave: posts the thank you in Discord.
    async def handle_thanks(request: web.Request) -> web.Response:
        if not bearer_ok(request, TOKEN):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)
        # 7 Oct 2026: a body that was valid JSON but not an object (a list or
        # a bare number) crashed on the next line and answered with a 500
        # error. It is refused as bad_json, the same as the bridge does.
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)

        message = str(body.get("message") or "").strip()
        if not message or len(message) > MAX_MESSAGE_LENGTH:
            return web.json_response({"ok": False, "error": "missing_message"}, status=400)

        await bot.wait_until_ready()

        channel = bot.get_channel(DONATIONS_CHANNEL_ID)
        if channel is None:
            try:
                channel = await bot.fetch_channel(DONATIONS_CHANNEL_ID)
            except Exception as e:
                print(f"donations_api: could not reach channel {DONATIONS_CHANNEL_ID}: {e!r}")
                return web.json_response({"ok": False, "error": "channel_unavailable"}, status=503)

        try:
            embed = discord.Embed(description=message, color=discord.Color.green())
            await channel.send(embed=embed)
        except Exception as e:
            print(f"donations_api: failed to send thank-you message: {e!r}")
            return web.json_response({"ok": False, "error": "channel_unavailable"}, status=503)

        return web.json_response({"ok": True})

    get_app().router.add_post("/v1/donations/thanks", handle_thanks)
    print("Donations thank-you API route registered: POST /v1/donations/thanks")
