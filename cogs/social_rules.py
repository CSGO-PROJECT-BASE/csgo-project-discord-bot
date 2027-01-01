"""
The rules and records of the social post reward: linked accounts, whether a
claim is allowed, strikes, UK days, and the sentences players and staff get.
NOT a cog. Reading the post itself is social_check.py in the main folder.
Split out of cogs/social_rewards.py on 19 Dec 2026.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

import botlog
import social_check
from social_check import SITES, SITE_NAMES, clean_handle, show_handle
from storage import data, save_data

STORE_KEY = "social_rewards"

STRIKES_TO_STOP = 3

RELINK_DAYS = 7

KEEP_CLAIM_DAYS = 400

CASES = 5


def store() -> dict:
    """data.json["social_rewards"]:
      config   {"claim_channel_id", "posts_channel_id", "panel_message_id"}
      accounts {discord id: {site: {"handle", "at"}}}
      owners   {"site:handle": discord id}
      claims   {post ref: claim record}
      days     {discord id: UK day of their last claim, "YYYY-MM-DD"}
      strikes  {discord id: number}
    """
    box = data.setdefault(STORE_KEY, {})
    for key in ("config", "accounts", "owners", "claims", "days", "strikes"):
        box.setdefault(key, {})
    return box


# ----------------------------------------------------------------------------
# UK days
# ----------------------------------------------------------------------------

def _uk_now() -> datetime:
    from cogs.comeback import uk_now
    return uk_now()


def uk_day() -> str:
    return _uk_now().strftime("%Y-%m-%d")


def next_uk_midnight() -> int:
    """When the next UK day starts, in seconds."""
    now = _uk_now()
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        from zoneinfo import ZoneInfo
        tomorrow = tomorrow.replace(tzinfo=ZoneInfo("Europe/London"))
    except Exception:  # noqa: BLE001
        pass
    return int(tomorrow.timestamp())


# ----------------------------------------------------------------------------
# Who's who
# ----------------------------------------------------------------------------

def linked_steam_id(user_id: int) -> str:
    from cogs.giveaways import linked_steam_id as proven
    return proven(user_id)


def is_staff(guild, member) -> bool:
    from cogs.identity_resets import is_staff as staff
    return staff(guild, member)


def strikes_of(user_id) -> int:
    try:
        return int(store()["strikes"].get(str(user_id)) or 0)
    except (TypeError, ValueError):
        return 0


def linked_handle(user_id, site: str) -> str:
    entry = store()["accounts"].get(str(user_id), {}).get(site)
    return entry.get("handle", "") if isinstance(entry, dict) else ""


def link_account(user_id, site: str, typed: str, now: float | None = None) -> tuple[bool, str]:
    """Link one of a player's accounts. Returns (ok, words for them)."""
    now = time.time() if now is None else now
    if site not in SITES:
        return False, "Pick TikTok, YouTube, X or Instagram."
    handle = clean_handle(site, typed)
    if not handle:
        return False, (f"That doesn't look like a {SITE_NAMES[site]} account. Type your account name "
                       "(like @yourname) or paste a link to your profile.")
    box = store()
    uid = str(user_id)
    key = f"{site}:{handle}"
    owner = box["owners"].get(key)
    if owner and owner != uid:
        return False, (f"{show_handle(site, handle)} is already linked to another member. If it's really yours, "
                       "open a ticket and staff will sort it.")
    mine = box["accounts"].setdefault(uid, {})
    current = mine.get(site) if isinstance(mine.get(site), dict) else None
    if current and current.get("handle") == handle:
        return True, f"Your {SITE_NAMES[site]} account {show_handle(site, handle)} is already linked."
    if current and now - float(current.get("at") or 0) < RELINK_DAYS * 86400:
        again = int(float(current.get("at") or 0) + RELINK_DAYS * 86400)
        return False, (f"You changed your linked {SITE_NAMES[site]} account recently. You can change it again "
                       f"<t:{again}:R>.")
    if current:
        box["owners"].pop(f"{site}:{current.get('handle')}", None)
    mine[site] = {"handle": handle, "at": int(now)}
    box["owners"][key] = uid
    save_data(data)
    botlog.decision("social", f"{uid} linked {site} {handle}")
    return True, (f"Linked your {SITE_NAMES[site]} account {show_handle(site, handle)}. Now post with **#ad** at "
                  f"the start and **#csgoproject** in the caption, then press **Claim today's reward**.")


def unlink_account(user_id, site: str) -> bool:
    box = store()
    mine = box["accounts"].get(str(user_id), {})
    current = mine.pop(site, None)
    if not isinstance(current, dict):
        return False
    box["owners"].pop(f"{site}:{current.get('handle')}", None)
    save_data(data)
    return True


# ----------------------------------------------------------------------------
# Claims
# ----------------------------------------------------------------------------

def claim_problem(user_id, steam_id: str, parsed, today: str) -> str:
    """Why this claim can't go ahead before the post is even read, or ""."""
    box = store()
    uid = str(user_id)
    if strikes_of(uid) >= STRIKES_TO_STOP:
        return ("You can't claim social rewards any more, because staff removed three of your posts. "
                "Open a ticket if you think that's wrong.")
    if not steam_id:
        return ("First connect your Discord in the launcher (Settings, **Connect Discord**), so the bot knows "
                "which launcher account gets the reward.")
    if not parsed:
        return ("That isn't a link to one TikTok, YouTube, X or Instagram post. Open your post, press Share, "
                "copy the link and paste it here.")
    site, post_id, _url = parsed
    ref = social_check.post_ref(site, post_id)
    if ref in box["claims"]:
        return "That post has already been used for a reward."
    if box["days"].get(uid) == today:
        return (f"You've already claimed today's reward. The next one opens at midnight UK time "
                f"(<t:{next_uk_midnight()}:R>).")
    if not linked_handle(uid, site):
        return f"Link your {SITE_NAMES[site]} account first: press **Link an account** in the claim channel."
    return ""


def log_claim(member, link: str, text: str) -> None:
    """One line in the bot's log for every claim, with what the player was
    told, so staff can see why a claim didn't go through (21 Nov 2026)."""
    try:
        name = getattr(member, "name", "") or "?"
        told = " ".join(str(text or "").replace("*", "").split())
        botlog.decision("social", f"claim by {name} ({member.id}) with {str(link or '').strip()[:200]}: "
                                  f"{told[:400]}")
    except Exception as error:  # noqa: BLE001
        botlog.swallowed("social: logging a claim", error)


def prune_claims(now: float | None = None) -> int:
    now = time.time() if now is None else now
    claims = store()["claims"]
    old = [ref for ref, claim in claims.items()
           if now - float(claim.get("at") or 0) > KEEP_CLAIM_DAYS * 86400]
    for ref in old:
        del claims[ref]
    return len(old)


# What a player reads after a claim that worked.
def success_text(claim: dict) -> str:
    given = int(claim.get("cases") or 0)
    lines = ["Thanks for posting about CS:GO Project!"]
    if given >= CASES:
        lines.append(f"**{CASES} cases** are in your launcher inventory.")
    elif given > 0:
        lines.append(f"**{given} cases** are in your launcher inventory. Staff have been told about the "
                     f"{CASES - given} that couldn't be made.")
    until = int(claim.get("supporter_until") or 0)
    if claim.get("web_state") == "done" and until:
        lines.append(f"You have **Supporter** until <t:{until}:f>. If you already have Supporter or Supporter+, "
                     "that stays as it is.")
    elif claim.get("web_state") == "already_today":
        lines.append("You already had today's day of Supporter.")
    else:
        lines.append("Your day of **Supporter** is on its way. It can take a few minutes.")
    lines.append(f"You can claim again from midnight UK time (<t:{next_uk_midnight()}:R>).")
    return "\n".join(lines)


def plain_web_problem(problem) -> str:
    """What staff need to do about the database API's answer (22 Nov 2026)."""
    text = str(problem or "")
    if "not_allowed" in text:
        return ("the database API on the VPS is an older copy that doesn't have the social reward in it. "
                "Put the 18 Nov database API files on the VPS and restart cs-db-api, then press Try again")
    if "social_post_reward.sql" in text or "migration_needed" in text:
        return ("the website database needs social_post_reward.sql run on it (HeidiSQL, as root), "
                "then press Try again")
    return text or "no answer from the database API"


# What a player reads when they ask how their claims stand.
def status_text(user_id) -> str:
    uid = str(user_id)
    box = store()
    lines = []
    mine = box["accounts"].get(uid, {})
    linked = [f"{SITE_NAMES[s]}: {show_handle(s, mine[s]['handle'])}" for s in SITES
              if isinstance(mine.get(s), dict)]
    lines.append("**Linked accounts:** " + (", ".join(linked) if linked else "none yet"))
    if not linked_steam_id(user_id):
        lines.append("**Launcher:** not connected. Press **Connect Discord** in the launcher's Settings first.")
    if box["days"].get(uid) == uk_day():
        lines.append(f"**Today's reward:** claimed. Next one <t:{next_uk_midnight()}:R>.")
    else:
        lines.append("**Today's reward:** ready to claim.")
    strikes = strikes_of(uid)
    if strikes:
        lines.append(f"**Strikes:** {strikes} of {STRIKES_TO_STOP}")
    return "\n".join(lines)


def claim_by_message(message_id: int):
    for ref, claim in store()["claims"].items():
        if message_id in (claim.get("message_id"), claim.get("review_message_id"), claim.get("fail_message_id")):
            return ref, claim
    return None, None


FAILED_AGAIN_DAYS = 7


def retry_failed_days(now: float | None = None) -> int:
    """At start-up, give claims whose day of Supporter gave up another go
    (22 Nov 2026). The bot is usually restarted after the website side is
    fixed, so the missing days then arrive by themselves. Only the last week."""
    now = time.time() if now is None else now
    count = 0
    for claim in store()["claims"].values():
        if claim.get("state") != "rewarded" or claim.get("web_state") != "failed":
            continue
        if now - float(claim.get("rewarded_at") or claim.get("at") or 0) > FAILED_AGAIN_DAYS * 86400:
            continue
        claim["web_state"] = "retry"
        claim["web_tries"] = 0
        claim["was_failed"] = True
        count += 1
    return count
