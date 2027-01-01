# Setting the bot up

## What it needs

**Dependencies** (`requirements.txt`):

- `discord.py >= 2.3.2`
- `python-dotenv >= 1.0.0`
- `aiohttp >= 3.9.0`

**Install & run:**

```bash
pip install -r requirements.txt
python bot.py
```

**Environment variables** (`.env` in the project root):

| Variable | Required | Purpose |
| --- | --- | --- |
| `DISCORD_TOKEN` | **Yes** | The bot token. Without it, `bot.py` exits immediately. |
| `OWNER_ROLE_ID` / `MODERATOR_ROLE_ID` | **Yes** | The ids of your Owner and Moderator roles. |
| `STAFF_CHANNEL_ID` | Recommended | The private channel staff messages go to. |
| `VERIFY_RESULT_CHANNEL_ID` | Recommended | The private channel that shows how each join check went. |
| `THANKS_CHANNEL_ID` / `DONATIONS_CHANNEL_ID` | Optional | Where thank-you messages for members go. |
| `SOCIAL_CATEGORY_ID` | Optional | The channel group for the social post reward. |
| `STEAM_API_KEY` | Optional | Enables real Steam account verification, vanity-URL resolution for Steam links typed into the join form and staff commands, and the Steam name sync. Get one at https://steamcommunity.com/dev/apikey |
| `ELO_API_BASE` | Optional | Base URL of the VPS Elo/stats API used by `/cs profile` and `/cs leaderboard`. Defaults to `https://api.example.com`. Only set this if the host/port changes. |
| `ROSTER_API_TOKEN` | Optional | Bearer token that protects the website roster endpoint. If unset, the roster API simply doesn't start (the rest of the bot runs normally). |
| `ROSTER_API_HOST` | Optional | Interface the roster API binds to. Default `127.0.0.1` (loopback). Set to `0.0.0.0` if the website runs on a different machine than the bot. |
| `ROSTER_API_PORT` | Optional | Port for the roster API. Default `8081`. Ignored if the host panel injects `SERVER_PORT`. |
| `DONATIONS_API_TOKEN` | Optional | Bearer token that protects the website's donation thank-you endpoint. If unset, that API simply doesn't start (the rest of the bot runs normally). |
| `VERIFY_API_TOKEN` | Optional | Password the launcher backend uses to ask whether a Steam account passed join verification (`GET /v1/verify/status`). If unset, the bot makes one itself and keeps it in `data.json`; `/cs verify apitoken` shows it. |
| `INVITE_API_URL` / `INVITE_API_TOKEN` | Recommended | The launcher backend's invite address (`https://api.example.com/v1/invites/for-player`) and its password (the token in `csgo_project_bot_invites.cfg` next to `CsgoProjectHost.exe`). With these the bot gets each approved player's invite code itself. |
| `DB_API_URL` | Optional | The website's internal database API, e.g. `https://db-api.example.com`. Needed for Donator/Supporter roles and thank-you messages. |
| `SUPPORTER_API_TOKEN` | Optional | Must equal `BOT_API_TOKEN` in the database API's `.env` on the VPS. It can only read roles and thank-yous. Without it and `DB_API_URL`, roles and thank-yous are off and the bot says so at startup. |
| `STATS_TOKEN` | Optional | The numbers dashboard token (in `csgo_project_stats.cfg` next to the host). Enables the 9am daily summary. |
| `STATUS_WEBSITE_URL` / `STATUS_BACKEND_URL` | Optional | What the status alerts check. Default to the website and `ELO_API_BASE`. |
| `RANK_HELPER_URL` / `RANK_HELPER_TOKEN` | Recommended | Our own rank helper on the host server (`https://rank.example.com`) and its password (the token in `rank_helper.cfg` in the rank helper folder). Reads Premier ratings and every season's Premier medal straight from the CS2 game servers. See the rank helper folder's READ ME. |
| `FACEIT_API_KEY` | Recommended | Official FACEIT Data API key. Current FACEIT levels on CS2 and CS:GO, whether a Steam account has a FACEIT account at all, and active FACEIT bans. |
| `LEETIFY_API_KEY` | Optional | Official Leetify API key. Extra source of Premier rating and FACEIT bans for verification. |
| `DISCORD_STATUS_TOKEN` | Recommended | 11 Nov 2026: the password the community host uses to ask which Discord account a player linked (`GET /v1/discord/status`) and for the list of every proven link (`GET /v1/discord/links`). Make up a long random password and put the SAME one in `csgo_project_discord_status.cfg` next to `CsgoProjectHost.exe` (line `token=`). While this line is missing the status route answers anybody, as it used to, and the links route does not exist. Add it only after the host and the launchers are updated (, "Who may read a link"). |
| `HOST_BANS_URL` | Optional | Turns on "launcher bans reach Discord" (10 Nov 2026): `https://api.example.com/v1/bot/bans`. Off while this line is missing. Needs the host route of the same name. |
| `HOST_BANS_TOKEN` | Optional | The password for `HOST_BANS_URL`. Leave it out and the bot uses `INVITE_API_TOKEN`, which is what the host route is meant to check. |
| `DEEPL_API_KEY` | Optional | Turns on auto translate (5 Dec 2026): messages in another language get an English translation posted under them. A key for DeepL's official API; the free plan gives 500,000 characters a month. Off while this line is missing. |
| `TRANSLATE_MONTHLY_CHARS` | Optional | The most characters the bot sends to DeepL in one month before it stops by itself. 950,000 when left out. |
| `CROSSBAN_API_TOKEN` | Recommended | Our server's token for CrossBan (crossban.heapy.xyz), the ban list shared between Discord servers. With it, our bans are shared and everyone is looked up when they apply and when they join. Get it or reset it in the CrossBan support server's token panel. Keep it private. |

**Keep `data.json` when you redeploy.** It holds all persistent state (tickets,
warnings, giveaways, auto-mod settings, welcome/leave settings, player
profiles/Elo, and more). Losing it resets everything.

### Required Discord bot permissions

Give the bot's role these permissions, and make sure it sits **above** any role
it needs to act on:

- **Ban Members** - for `/cs mod ban` / `unban`
- **Kick Members** - for `/cs mod kick`
- **Moderate Members** - for `/cs mod mute` / `unmute` and timeout logging
- **Manage Roles** - for auto-mod's spam channel-mute (removing Send Messages
  from an offender in a channel)
- **Manage Channels** - for creating/deleting ticket channels
- **Manage Nicknames** - for syncing linked players' nicknames to their Steam
  name . The bot's role must sit **above** anyone whose nickname it
  should manage; it can never rename the server owner.
- **Manage Messages** - for `/cs mod purge`, `/cs mod deletehistory` and slowmode
- **Manage Threads** - so `/cs mod deletehistory` can read private archived threads and reopen an archived thread when Discord asks for that
- **View Audit Log** - so the logger can attribute moderator message deletions, and so CrossBan gets the reason for a right-click ban
- **Read Message History**, **Send Messages**, **Embed Links** - general operation

### Privileged intents

`bot.py` enables the **members**, **message content**, **presences**, and
**reactions** privileged intents. You must also toggle these on in the
**Discord Developer Portal → your application → Bot → Privileged Gateway
Intents**:

- **Server Members Intent**
- **Message Content Intent**
- **Presence Intent** (required for live online/offline status in the roster API —
  without it the bot refuses to log in with `PrivilegedIntentsRequired`)

### How commands sync

The bot registers commands **per-guild only** (never globally). On the first
`on_ready` it copies the command tree into each guild the bot is in, syncs,
then wipes any leftover global commands. This is deliberate: per-guild syncs
are instant, and mixing global + guild registrations caused duplicate command
entries and `CommandSignatureMismatch` errors.

The upload is skipped when nothing changed: after a sync the bot keeps a
fingerprint of the commands and the versions Discord gave them in
`command_sync_state.json` (next to `data.json`). If the code's commands and
Discord's copy both still match on the next start, it prints "sync skipped".
New code, a wiped registry or a missing file all sync as before, so deleting
that file is always safe. Likewise the global wipe is only sent when Discord
reports leftover global commands.

If you ever need to completely wipe Discord's command registry for this app and
start clean, run the one-time maintenance script and then go back to `bot.py`:

```bash
python reset_commands.py
```

## Every command

Made from the code. Type `/cs` in Discord to see the ones you are allowed to use.

| Command | What it does |
|---|---|
2026-12-30 22:20:20 UTC  INFO     cs: ============================================================
2026-12-30 22:20:20 UTC  INFO     cs: Bot starting. Log files: logs/bot.log and logs/errors.log
2026-12-30 22:20:20 UTC  WARNING  discord.client: PyNaCl is not installed, voice will NOT be supported
2026-12-30 22:20:20 UTC  WARNING  discord.client: davey is not installed, voice will NOT be supported
STEAM_API_KEY not set - Steam name auto-sync is disabled (linked names won't refresh and nicknames won't update).
ROSTER_API_TOKEN not set in .env - roster API disabled (the website's Team page will show no online status until this is set).
DISCORD_BRIDGE_TOKEN not set in .env - Discord link bridge disabled (the launcher's Connect button won't be able to sync links or nicknames to this bot).
Discord name sync registered: POST /v1/discord/name-sync, catch-up every 30 minutes
  WARNING: DISCORD_STATUS_TOKEN is not set - GET /v1/discord/status answers anyone who knows a Steam id. Add it to .env once the host and launchers are updated.
Discord link flow DISABLED - missing in .env: DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET, DISCORD_OAUTH_REDIRECT. The launcher's Connect Discord button will not work until these are set.
DONATIONS_API_TOKEN not set in .env - donations thank-you API disabled (the website will keep recording donations correctly, it just won't be able to post the thank-you message into Discord).
Verification status route registered: GET /v1/verify/status
Website verification routes registered: /v1/verify/web/apply, state, answer
Supporter roles DISABLED - missing in .env: DB_API_URL, SUPPORTER_API_TOKEN. Supporter/Supporter+ roles and thank-you messages won't be handled until these are set.
Supporter roles registered: /cs roles setup | sync | status | check | me
2026-12-30 22:20:20 UTC  INFO     cs: Launcher bans to Discord is off (HOST_BANS_URL is not set in .env).
2026-12-30 22:20:20 UTC  INFO     cs: Launcher account unlock requests are off: The bot doesn't know the host's address. Set HOST_BOT_URL (or HOST_BANS_URL) and INVITE_API_TOKEN in the bot's .env.
2026-12-30 22:20:21 UTC  INFO     cs: Auto translate: no DEEPL_API_KEY in .env, so nothing is translated.
2026-12-30 22:20:21 UTC  INFO     cs: Ban appeals: DB_API_URL and SUPPORTER_API_TOKEN are not in .env, so appeals are off.
2026-12-30 22:20:21 UTC  INFO     cs: Crash tickets from the launcher are off: The bot doesn't know the host's address. Set HOST_BOT_URL (or HOST_BANS_URL) and INVITE_API_TOKEN in the bot's .env.
2026-12-30 22:20:21 UTC  INFO     cs: Player messages: DB_API_URL and SUPPORTER_API_TOKEN are not in .env, so they are off.
| `/cs automod addword` | Add a banned word |
| `/cs automod exempt` | Exempt a role from auto-mod |
| `/cs automod honeypot` | Set up the hacked account trap |
| `/cs automod honeypotstatus` | Trap channel status |
| `/cs automod invites` | Block invite links on or off |
| `/cs automod listwords` | List banned words |
| `/cs automod mentionlimit` | Max mentions per message |
| `/cs automod mutes` | Spam mutes running now |
| `/cs automod removeword` | Remove a banned word |
| `/cs automod spam` | Spam detection on or off |
| `/cs automod toggle` | Turn auto-mod on or off |
| `/cs automod translate` | Translate chat to English |
| `/cs automod unmute` | End a spam mute now |
| `/cs botlogs` | Get the bot's log files |
| `/cs close` | Close the current ticket |
| `/cs comeback channel` | Where players' answers are posted |
| `/cs comeback enable` | Come-back messages on or off |
| `/cs comeback news` | 14-day text, or auto = News post |
| `/cs comeback optin` | Allow come-back messages again |
| `/cs comeback optout` | Stop come-back messages to you |
| `/cs comeback preview` | Send yourself a preview |
| `/cs comeback status` | Is it on, and the answers |
| `/cs creator list` | Who said they are a content creator |
| `/cs creator setup` | Make the creators channel |
| `/cs crossban add` | Add an older ban to CrossBan |
| `/cs crossban check` | Check the whole server on CrossBan |
| `/cs crossban lookup` | Look up one person on CrossBan |
| `/cs crossban settings` | Change how the bot uses CrossBan |
| `/cs crossban status` | Is CrossBan working |
| `/cs giveaway end` | End early |
| `/cs giveaway list` | List giveaways |
| `/cs giveaway reroll` | Pick new winners |
| `/cs giveaway start` | Start a giveaway |
| `/cs giveaway stoprepeat` | Stop a repeat |
| `/cs installhelp channel` | Channel for installer reports |
| `/cs installhelp invite` | Invite the installer offers |
| `/cs installhelp test` | Post a test report |
| `/cs leaderboard` | Show the top players |
| `/cs league status` | League teams in Discord |
| `/cs league sync` | Update team roles and channels now |
| `/cs live daily` | Daily info post and channel |
| `/cs live feedback` | Feedback and staff channels, score |
| `/cs live pugs` | Match ping: players needed and gap |
| `/cs live refresh` | Update the counters and picture now |
| `/cs live setup` | Make the live counters and channels |
| `/cs live status` | What is set up and working |
| `/cs live updates` | Channel for update pings |
| `/cs mod ban` | Ban a member from the server |
| `/cs mod clearwarnings` | Clear all warnings for a member |
| `/cs mod deletehistory` | Delete someone's messages everywhere |
| `/cs mod kick` | Kick a member from the server |
| `/cs mod mute` | Timeout a member (e.g. 10m, 2h, 1d) |
| `/cs mod purge` | Bulk delete recent messages |
| `/cs mod resettoken` | Unlock a launcher account: reset its identity token on the host |
| `/cs mod slowmode` | Set slowmode (0 turns it off) |
| `/cs mod unban` | Unban a user by their ID |
| `/cs mod unmute` | End a member's timeout and any spam mute |
| `/cs mod warn` | Warn a member (logged and DMed) |
| `/cs mod warnings` | View a member's warning history |
| `/cs profile` | View a player's stats |
| `/cs roles check` | One member's supporter status |
| `/cs roles me` | Check your supporter membership |
| `/cs roles setup` | Supporter roles and channel |
| `/cs roles status` | Last role sync result |
| `/cs roles sync` | Sync supporter roles now |
| `/cs serverinfo` | Show information about this server |
| `/cs setlogs` | Set the log channels |
| `/cs setroles setup` | Make the set-roles channel |
| `/cs setroles status` | Ping roles and member counts |
| `/cs setup` | Create the ticket panel |
| `/cs social setup` | Staff: set up post rewards |
| `/cs social strikes` | Staff: see/set strikes |
| `/cs social unlink` | Staff: free a linked account |
| `/cs status channel` | Alert channel |
| `/cs status daily` | Yesterday |
| `/cs status hours` | Ping hours, UK |
| `/cs status now` | Check now |
| `/cs status ping` | Who to ping |
| `/cs status quiet` | Pause alerts |
| `/cs status servers` | ip:port list |
| `/cs status test` | Test alert |
| `/cs ticket add` | Add a user to the current ticket |
| `/cs ticket export` | Admin: closed tickets file |
| `/cs ticket remove` | Remove a user from this ticket |
| `/cs userinfo` | Show information about a member |
| `/cs verify apitoken` | Show the launcher backend's password |
| `/cs verify approve` | Approve a member by hand |
| `/cs verify autosetup` | Do the whole verification setup for you |
| `/cs verify check` | Dry run check of a Steam account |
| `/cs verify codes` | Approved players waiting for a code |
| `/cs verify deny` | Deny a member by hand |
| `/cs verify grandfather` | Give Verified to every current member |
| `/cs verify panel` | Post the verification panel |
| `/cs verify pending` | Everyone waiting on a review |
| `/cs verify public` | Set if a channel is public |
| `/cs verify recheck` | Check a member again |
| `/cs verify recheckall` | Recheck everyone the bot turned down |
| `/cs verify reset` | Let a member apply again now |
| `/cs verify sendcode` | DM a member their invite code |
| `/cs verify settings` | View or change the requirements |
| `/cs verify setup` | Set verification channels and roles |
| `/cs verify status` | Show a member's application |
| `/cs verify unchecked` | Verified members never checked |
| `/cs verify unlock` | Undo the channel hiding |
| `/cs welcome setjoin` | Configure the welcome message |
| `/cs welcome setleave` | Configure the leave message |
| `/cs welcome test` | Preview the welcome message |
| `/cs welcome toggle` | Welcome or leave messages on/off |
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: AutoMod.lift_spam_mutes' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/automod.py", line 240, in _before_lift
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: Giveaways.check_giveaways' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/giveaways.py", line 503, in before_check_giveaways
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: _register_name_sync.<locals>.name_catchup' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 196, in _call_loop_function
  File "/tmp/wk/bot/cogs/discord_link.py", line 380, in before_name_catchup
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='Task-2' coro=<Comeback.send_unsent_answers() done, defined at /tmp/wk/bot/cogs/comeback.py:543> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/tmp/wk/bot/cogs/comeback.py", line 544, in send_unsent_answers
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: Profiles.convert_links_at_start' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/profiles.py", line 528, in before_convert_links_at_start
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: ResultDelivery.tidy_results' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/verify_results.py", line 359, in _before_tidy_results
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: OwedChecks.owed_checks' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/verify_recheck.py", line 330, in _before_owed_checks
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: StatusWatch.watch' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/status_watch.py", line 413, in before_watch
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: StatusWatch.daily' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/status_watch.py", line 494, in before_daily
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: LiveInfo.counters' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/live_info.py", line 388, in before_counters
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: LiveInfo.minute' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/live_info.py", line 409, in before_minute
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: LiveInfo.regions' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/live_info.py", line 537, in before_regions
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: Comeback.daily' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/comeback.py", line 506, in before_daily
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: League.loop' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/league.py", line 481, in before_loop
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: Honeypot.retry_unbans' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/honeypot.py", line 509, in _before_retry
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: CrossBan.retry_unsent' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/crossban.py", line 292, in _before_retry
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: Feedback.counter' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/feedback.py", line 402, in before_counter
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: Feedback.retry' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/feedback.py", line 438, in before_retry
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method
2026-12-30 22:20:21 UTC  ERROR    asyncio: Task exception was never retrieved
future: <Task finished name='discord-ext-tasks: SocialRewards.retry_loop' coro=<Loop._loop() done, defined at /usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py:208> exception=RuntimeError('Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method')>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 210, in _loop
  File "/usr/local/lib/python3.13/site-packages/discord/ext/tasks/__init__.py", line 194, in _call_loop_function
  File "/tmp/wk/bot/cogs/social_rewards.py", line 631, in before_retry
  File "/usr/local/lib/python3.13/site-packages/discord/client.py", line 1230, in wait_until_ready
RuntimeError: Client has not been properly initialised. Please use the login method or asynchronous context manager before calling this method

