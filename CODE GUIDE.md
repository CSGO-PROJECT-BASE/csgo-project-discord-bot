# CS:GO Project Discord bot: code guide

A Python bot. `bot.py` starts it and loads every file in the folder cogs. Each of those is one part you can take out by itself.

Every file also says at the top what it does, and the bigger functions have a note above them. Three words in capitals have a fixed meaning in the code:

- **UNFINISHED** - not done. The code is commented out, and the note says what is missing.
- **NOT CONNECTED** - it works, but nothing in this release uses it. Most of it was called by our staff screens, which are not in here.
- **NOT USED** - old code that was replaced, kept because a test or another file still mentions it.

Dates in the notes are the day something was made or changed. "Review" means a second person read the change.

Some notes mention a file that is not in this release: our own plans (names in capitals that end in .md) and the scripts for our own servers. You don't need them.

## How it is built up

- **`storage.py`** keeps everything the bot remembers in one file, data.json.
- **`webapp.py`** is the bot's own web address. The host and the website call it.
- **`host_api.py`** is the other way round: the bot asks the host.
- **`cogs`**: a file with "Part" in its first line has commands or watches messages. The files that end in _common, _forms and _rules belong to the part with the same first word.

## Where to change common things

| You want to | Go to |
| --- | --- |
| Tokens, channels and roles | the file .env. `SETUP.md` lists every line |
| Who counts as staff | `shared.py` |
| The rules for new members | `cogs/verify_rules.py` for the rules, `cogs/verify_sources.py` for where it looks |
| The text of the welcome | `cogs/welcome.py` |
| The kinds of tickets | `cogs/ticket_topics.py` |
| Forbidden words and spam | `cogs/automod.py`, or its commands |
| Roles members pick themselves | `cogs/set_roles.py` |
| Take a part out | take its file out of the folder cogs |
| Add a part | copy a small one such as `cogs/welcome.py` |

## Every file

Pictures, fonts, other people's code and generated word lists are left out.

### The top folder

| File | What it does |
| --- | --- |
| bot.py | Starts the bot, loads the 35 parts, sends the command list to Discord only when it changed, logs errors. |
| botlog.py | The log files: bot.log has everything, errors.log only problems. |
| crossban_api.py | Talks to the CrossBan site. |
| host_api.py | Asks the host to do something, and what the host can do. |
| playstyle_card.py | Draws the playstyle picture. |
| requirements.txt | The packages the bot needs. |
| reset_commands.py | Run once by hand: wipes all commands from Discord. Then start bot.py again. |
| SETUP.md | How to set the bot up, and every command. |
| shared.py | The /cs command itself, the staff check, notes about bans and deletes so nothing is told twice. |
| social_check.py | Reads a post from TikTok, YouTube, X or Instagram and its date. |
| storage.py | Reads and saves data.json, players' Steam links, the owner and moderator roles. |
| translate_text.py | Guesses if a text is English, and asks DeepL. |
| webapp.py | The one web address the bot has, shared by every part that is asked something. |
| when_to_play_card.py | Draws the "when to play" picture. |

### cogs

| File | What it does |
| --- | --- |
| __init__.py | Empty, makes the folder readable for Python. |
| automod.py | A part of the bot (cog). /cs automod toggle, addword, removeword, listwords, invites, spam, unmute, mutes, mentionlimit, exempt. |
| ban_appeals.py | A part of the bot (cog) without commands. Website appeals become staff tickets, with Accept and Deny. |
| ban_on_request.py | Staff see a ban (only the one who presses) before a sign-in reset, and what the player is told after it. |
| comeback.py | A part of the bot (cog). Messages to players who stopped. /cs comeback enable, news, channel, status, preview, optout, optin. |
| comeback_news.py | Makes that message from the newest news post. |
| crash_tickets.py | A part of the bot (cog) without commands. |
| creators.py | A part of the bot (cog). The channel for content creators. /cs creator setup, list. |
| crossban.py | A part of the bot (cog). The shared ban list. /cs crossban check, lookup, add, status, settings. |
| discord_bridge.py | A part of the bot (cog) without commands. The host tells the bot about a new or removed link. |
| discord_link.py | A part of the bot (cog) without commands. Connect Discord from start to end, and nicknames follow the launcher name. |
| disk_warning.py | A part of the bot (cog) without commands. |
| donations_api.py | A part of the bot (cog) without commands. OLD way for the website to post a thank-you. supporter_roles does it now. |
| feedback.py | A part of the bot (cog). The feedback channel, reviews, the score channel. /cs live feedback. |
| feedback_channels.py | Finds the staff notifications channel, for other parts too. |
| feedback_common.py | Settings, wording, messages. |
| feedback_forms.py | Buttons and forms. |
| feedback_support_rating.py | Sends our support rating to the website. |
| feedback_website.py | Sends reviews to the website, reads the score. |
| gift_messages.py | The private message for somebody who won a membership. In no upload folder yet. Stays quiet about the bot's own giveaways. |
| giveaway_membership.py | Supporter or Supporter+ as a giveaway prize: who can win, giving it, trying again, the words. |
| giveaways.py | The live one, plus the membership and days choices. |
| history_delete.py | Deletes everything one person wrote. |
| honeypot.py | A part of the bot (cog). The trap channel for hacked accounts. /cs automod honeypot, honeypotstatus. |
| host_bans.py | A part of the bot (cog) without commands. A ban for good in the launcher also bans on Discord, and an unban lifts it. |
| host_feed.py | Asks the host for its feed of live numbers and teams, keeps it 50 seconds. |
| identity_resets.py | A part of the bot (cog) without commands. A player asks for a launcher sign-in reset, staff press yes or no. |
| installer_help.py | A part of the bot (cog). Problem reports from the installer. /cs installhelp channel, invite, test. |
| league.py | A part of the bot (cog). Role and channel for each team. /cs league status, sync. |
| league_common.py | Settings, names, who is linked. |
| league_hours_form.py | Asks when you can play. |
| league_times.py | The board with times. |
| live_info.py | A part of the bot (cog). Live counters, daily info, update ping, match ping. /cs live setup, status, refresh, daily, updates, pugs. |
| live_regions.py | A role for each region. |
| live_settings.py | What /cs live remembers. |
| logs.py | A part of the bot (cog). /cs setlogs. Writes edits, deletes, bans, names and voice in the log channel. |
| moderation.py | A part of the bot (cog). /cs mod ban, unban, kick, mute, unmute, resettoken, warn, warnings, clearwarnings, purge, deletehistory, slowmode. |
| player_messages.py | A part of the bot (cog) without commands. Tickets for players without Discord, there and back. |
| profiles.py | A part of the bot (cog). /cs profile, /cs leaderboard. Keeps Steam names fresh. |
| roster_api.py | A part of the bot (cog) without commands. Tells the website the staff list (/roster) and the join rules (/join-rules). |
| set_roles.py | A part of the bot (cog). The channel to pick pings yourself. /cs setroles setup, status. |
| social_forms.py | Its panel, buttons and forms. |
| social_rewards.py | A part of the bot (cog). A day of Supporter and cases for a post. /cs social setup, unlink, strikes. |
| social_rules.py | Its rules, linked accounts and strikes. |
| status_rules.py | Its rules and words. |
| status_watch.py | A part of the bot (cog). Warns when something is down, morning message. /cs status channel, servers, now, daily, test, ping, hours, quiet. |
| supporter_roles.py | The live one, plus: no thank-you for a membership that was won. |
| ticket_categories.py | Finds or makes a category with room: Discord allows 50 channels. |
| ticket_close.py | Close form with reason and stars, the saved talk, deleting the channel. |
| ticket_common.py | Small shared pieces. |
| ticket_export.py | A part of the bot (cog). Gives an admin the closed tickets of a time span as a file, with names and ids taken out. |
| ticket_forms.py | The panel's buttons and forms. |
| ticket_open.py | Opening a ticket: open_ticket() makes the private channel and its first message, whoever asked for it (the ticket panel, creator codes, launcher unlocks). |
| ticket_panel.py | The panel message and the rating on it. |
| ticket_rating.py | Reads and adds up stars. |
| ticket_rating_dm.py | Asks for stars by private message when staff closed it. |
| ticket_topics.py | The keys may never change. |
| tickets.py | A part of the bot (cog). Listens for buttons and deleted channels. |
| translate.py | A part of the bot (cog). English under a message in another language. /cs automod translate. |
| utility.py | A part of the bot (cog). /cs serverinfo, userinfo, botlogs. |
| verification.py | A part of the bot (cog). The main flow: application, checks, approve, deny, recheck, review. |
| verify_api.py | Tells the host if a Steam account was approved. |
| verify_commands.py | /cs verify setup, panel, settings, check, approve, deny, recheck, recheckall, status, codes, sendcode, unchecked, pending, reset. |
| verify_common.py | The /cs verify group, settings, records, wording. |
| verify_forms.py | Join form, Start button, staff buttons. The button ids may never change. |
| verify_invites.py | Asks the host for an invite code and sends it. |
| verify_recheck.py | Checks people again, and those let in while a site didn't answer. |
| verify_report.py | The card staff see. |
| verify_results.py | Tells the player: private message, private thread or "Show my result". |
| verify_rules.py | The rules and the one decision: yes, look at it, or no. |
| verify_setup.py | /cs verify autosetup, unlock, public, apitoken, grandfather. |
| verify_sources.py | Asks Steam, our rank helper, FACEIT, Leetify, CSTracker, FastCup and CrossBan. |
| verify_web.py | The same check for the website's form. |
| welcome.py | A part of the bot (cog). Join and leave messages. /cs welcome setjoin, setleave, toggle, test. |

### tests

| File | What it does |
| --- | --- |
| conftest.py | Made-up settings for every test, and keeps data.json away. |
| test_autosetup.py | Autosetup and unlock, in the right order. |
| test_ban_appeals.py | Appeals become tickets. |
| test_ban_on_request.py | A banned player asks for help with signing in. |
| test_botlog.py | Log files, and /cs stays under 7,500 characters. |
| test_close_form_after_restart.py | A close form still works after a restart. |
| test_comeback.py | Come-back messages. |
| test_comeback_news.py | The news message. |
| test_crash_tickets.py | . Crash tickets from the launcher (cogs/crash_tickets.py). |
| test_creators_tickets_automod.py | Creators, 50 channel limit, spam mutes. |
| test_crossban.py | The shared ban list. |
| test_cstracker_api.py | The cheater score. |
| test_delete_history.py | Delete everything by one person. |
| test_discord_link_ticket.py | Only you can link your Discord. |
| test_discord_status_token.py | Who may read a link. |
| test_disk_warning.py | : the private low disk warning (cogs/disk_warning.py). |
| test_esplay.py | : Esportal's players moved to Esplay. |
| test_fastcup.py | : a FastCup CS2 5v5 rating of 750+ meets the rank rule, read from the public profile page of a link the player gives in the form. |
| test_feedback.py | Reviews and feedback. |
| test_flow.py | Approve, deny, review. |
| test_gift_told_once.py | A giveaway winner is told once, not twice. |
| test_giveaway_membership.py | Memberships as a giveaway prize. |
| test_honeypot.py | The trap channel. |
| test_host_api.py | An older host that doesn't know a question. |
| test_host_bans.py | Launcher bans on Discord. |
| test_integration.py | The real part in a real bot, no sign-in. |
| test_invites.py | Invite codes on approval: the bot asks the launcher backend for a code, tells players who already have an account to just sign in, and tells staff exactly who still needs a code whenever it can't get one. |
| test_join_rules.py | Join rules for the website. |
| test_live_league.py | Set roles, live numbers and league. |
| test_name_sync.py | Nicknames follow the launcher. |
| test_player_messages.py | Tickets from the website. |
| test_private_results.py | Results stay private. |
| test_rank_helper.py | Answers of the rank helper. |
| test_rank_helper_wait.py | It gets more time. |
| test_social_rewards.py | Social post reward: social_check.py and cogs/social_rewards.py. |
| test_staff_tickets.py | Tickets opened by staff. |
| test_status_watch.py | Morning check and warnings. |
| test_steam64_links.py | Steam links kept as numbers. |
| test_supporter_roles.py | Roles and thank-yous. |
| test_ticket_export.py | Names are hidden in the export. |
| test_ticket_form_and_rating.py | Ticket forms and stars. |
| test_translate.py | Tests of the translator. |
| test_typed_link_names.py | Names only follow proven links. |
| test_unlogged_roles.py | Hours in both games, roles in the log. |
| test_unmute_unlock_giveaways.py | Unmute, account resets, giveaway pay. |
| test_upload_complete.py | Every upload folder has all the files its files need. Set BOT_UPLOADS when the bot is tested somewhere else. |
| test_vanity.py | Own-name Steam links. |
| test_verification.py | Tests for cogs/verify_sources.py: the decision rules against the Rule 18 requirements.: the cstracker.gg and csst.at page readers were removed along with those sources, and their tests with them.) Run with: python -m pytest ... |
| test_verify_no_answer.py | A site that doesn't answer is not a yes. |
| test_verify_rules_off.py | A rule set to 0 is off. |
| test_verify_web.py | The check through the website. |
| test_wrong_steam_account.py | Our own Steam link pasted in the form. |
