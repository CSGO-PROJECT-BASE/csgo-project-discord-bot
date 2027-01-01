"""
Rules and words of the status watch (24 December 2026). No Discord and no
network in here, so all of it can be tested by itself. Used by status_watch.py.
Not a part of its own: it is not in bot.py's list.

A check answers True (up), False (down) or None (could not be checked). None is
never counted as up or as down, and is always said as "not checked".

What is kept in data.json, status_watch -> "outages", one entry for each thing
that is down:
  since    when it was first seen down
  until    when it was seen up again (0 = still down)
  broken   down often enough in a row to count
  told     the channel has had the message
  pinged   somebody was pinged for it (or it was told in ping hours)
No addresses, names or ids of players ever go in a message.
"""
from __future__ import annotations

import datetime

EXPECTED_SERVERS = 8
CHECKS_IN_A_ROW = 3          # one check a minute
SERVER_CHECKS_IN_A_ROW = 5   # game servers restart by themselves every 6 hours
UP_AGAIN_CHECKS = 2          # so something going up and down doesn't fill the channel
PING_FROM_HOUR = 8           # the owner, 24 Dec 2026: pings 8am to 10pm UK, none in between
PING_TO_HOUR = 22
GB = 1024 ** 3
BACKUP_TOO_OLD_SECONDS = 26 * 3600   # made every morning about 05:30 UK
MENDED_KEEP = 40

NAMES = {
    "host": "the host",
    "database": "the database",
    "website": "the website",
    "website_data": "the website's link to the database",
    "backup": "the nightly backup",
}
WRONG = {
    "host": "The host doesn't answer, so players can't sign in or search for a match. "
            "Look on the VPS if the host is running, and start it if not.",
    "database": "The host is on, but the database doesn't answer, so nothing can be saved. "
                "Look on the VPS if the database is running and the disk isn't full.",
    "website": "The website doesn't open. Look at the website's hosting page if the site is running.",
    "website_data": "The website is open, but it can't reach the database, so pages with player numbers are empty. "
                    "Look on the VPS if the website's database service is running.",
    "backup": "Last night's backup is missing or not right. Ask the team to read the backup log on the VPS.",
}


# ---------------------------------------------------------------------------
# UK time

try:
    from zoneinfo import ZoneInfo
    UK = ZoneInfo("Europe/London")
except Exception:  # no time zone data on this host: work it out by hand
    UK = None


def uk_at(when: float) -> datetime.datetime:
    """A moment (unix time) as UK time, with or without time zone data installed."""
    utc = datetime.datetime.fromtimestamp(when, datetime.timezone.utc)
    if UK is not None:
        return utc.astimezone(UK)
    # British Summer Time runs from 01:00 UTC on the last Sunday of March to
    # 01:00 UTC on the last Sunday of October.
    def last_sunday(month):
        day = datetime.datetime(utc.year, month, 31, 1, tzinfo=datetime.timezone.utc)
        return day - datetime.timedelta(days=(day.weekday() + 1) % 7)
    summer = last_sunday(3) <= utc < last_sunday(10)
    return utc + datetime.timedelta(hours=1 if summer else 0)


def clock(when: float, now: float) -> str:
    """"14:05", with the day in front when it was not today."""
    then, today = uk_at(when), uk_at(now)
    text = f"{then:%H:%M}"
    return text if then.date() == today.date() else f"{then.day} {then:%B} {text}"


def ping_hours(hour: int, start: int, end: int) -> bool:
    """Is this hour inside the ping hours? start 8, end 22: from 8:00 up to 21:59."""
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


# ---------------------------------------------------------------------------
# Counting

def is_server(key: str) -> bool:
    return key.startswith("server ")


def server_number(key: str) -> int:
    return int(key.split(" ")[1])


def count(outages: dict, counters: dict, mended: list, results: dict, now: float) -> None:
    """One round of checks. counters is kept in memory only: {key: [down in a row, up in a row]}."""
    for key in [k for k in outages if k not in results]:      # a server taken off the list
        del outages[key]
    for key, (up, _detail) in results.items():
        if up is None:
            continue
        row = counters.setdefault(key, [0, 0])
        item = outages.get(key)
        if up:
            row[0], row[1] = 0, row[1] + 1
            if item is None:
                continue
            if item["broken"]:
                if row[1] >= UP_AGAIN_CHECKS:
                    item["broken"], item["until"] = False, now
                    if not item["told"]:                       # quiet time, or Discord was down
                        remember_mended(mended, key, item)
                        del outages[key]
            elif not item["told"]:                             # one missed answer, nothing more
                del outages[key]
        else:
            row[0], row[1] = row[0] + 1, 0
            if item is None:
                item = outages[key] = {"since": now, "until": 0, "broken": False, "told": False, "pinged": False}
            elif row[0] == 1 and not item["broken"] and not item["told"]:
                item["since"] = now             # an old single miss; this is a new beginning
            if row[0] >= (SERVER_CHECKS_IN_A_ROW if is_server(key) else CHECKS_IN_A_ROW):
                item["broken"], item["until"] = True, 0


def remember_mended(mended: list, key: str, item: dict) -> None:
    mended.append({"key": key, "since": item["since"], "until": item["until"]})
    del mended[:-MENDED_KEEP]


def down_now(results: dict) -> set:
    """What answered "down" in this very round. Only that may be announced: something can still
    count as broken while its newest answer is good, or while it can't be checked."""
    return {k for k, (up, _detail) in results.items() if up is False}


def new_ones(outages: dict, results: dict) -> list:
    down = down_now(results)
    return [k for k, i in outages.items() if i["broken"] and not i["told"] and k in down]


def back_ones(outages: dict) -> list:
    return [k for k, i in outages.items() if i["told"] and not i["broken"]]


def ping_owed(outages: dict, results: dict) -> list:
    """Told in the night without a ping, and still down."""
    down = down_now(results)
    return [k for k, i in outages.items() if i["broken"] and i["told"] and not i["pinged"] and k in down]


# ---------------------------------------------------------------------------
# Words

def and_list(parts: list) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def servers_named(numbers: list) -> str:
    return ("server " if len(numbers) == 1 else "servers ") + and_list([str(n) for n in sorted(numbers)])


def names(keys: list) -> str:
    parts = [NAMES[k] for k in NAMES if k in keys]
    numbers = [server_number(k) for k in keys if is_server(k)]
    if numbers:
        parts.append("game " + servers_named(numbers))
    return and_list(parts)


def servers_wrong(numbers: list, watched: int, answering: int) -> str:
    if watched > 1 and len(numbers) == watched:
        return f"None of the {watched} game servers answers, so nobody can play a match. Look if the game server machine is on."
    verb = "doesn't" if len(numbers) == 1 else "don't"
    others = f" {answering} of {watched} do." if answering else ""
    return f"Game {servers_named(numbers)} {verb} answer.{others} Ask the team to look at it."


def wrong_lines(keys: list, outages: dict, results: dict, now: float) -> list:
    """One line for each thing in keys. All servers that are down share one line."""
    lines = [f"{WRONG[k]} Since {clock(outages[k]['since'], now)}." for k in NAMES if k in keys]
    if any(is_server(k) for k in keys):
        servers = {k: v[0] for k, v in results.items() if is_server(k)}
        down = [k for k, up in servers.items() if up is False and k in outages and outages[k]["broken"]]
        first = min(outages[k]["since"] for k in down)
        lines.append(f"{servers_wrong([server_number(k) for k in down], len(servers), sum(1 for up in servers.values() if up))} Since {clock(first, now)}.")
    return lines


def alert_text(new: list, back: list, outages: dict, results: dict, now: float) -> str:
    lines = []
    if new:
        lines.append("**Something is down**")
        lines += wrong_lines(new, outages, results, now)
    for (since, until), keys in same_times(back, outages, now).items():
        lines.append(f"**Back up:** {names(keys)}. Down from {since} to {until}.")
    return "\n".join(lines)


def same_times(keys: list, items: dict, now: float) -> dict:
    groups = {}
    for key in keys:
        when = (clock(items[key]["since"], now), clock(items[key]["until"], now))
        groups.setdefault(when, []).append(key)
    return groups


def still_text(owed: list, outages: dict, results: dict, now: float) -> str:
    return "\n".join(["**Still down since the night**"] + wrong_lines(owed, outages, results, now))


def mended_lines(mended: list, now: float) -> list:
    groups = {}
    for m in mended:
        groups.setdefault((clock(m["since"], now), clock(m["until"], now)), []).append(m["key"])
    return [f"Broke and is fine again: {names(keys)}, down from {since} to {until}." for (since, until), keys in groups.items()]


# ---------------------------------------------------------------------------
# The host's answers

def whole_number(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def read_health(answer: dict, now: float) -> dict:
    """The host's GET /v1/bot/health as {"database": (up, detail), "backup": (up, detail)}."""
    database = answer.get("database")
    said = database.get("ok") if isinstance(database, dict) else None
    out = {"database": (said, "answers" if said else "doesn't answer") if isinstance(said, bool)
           else (None, "the host couldn't say")}

    backup = answer.get("backup")
    if not isinstance(backup, dict) or backup.get("looked") is not True:
        out["backup"] = (None, "the host couldn't look in the backup folder")
        return out
    at, size, before = backup.get("newestAt"), backup.get("sizeBytes"), backup.get("previousSizeBytes")
    if at is None:
        out["backup"] = (False, "there is no finished backup")
    elif not whole_number(at) or not whole_number(size) or size < 0 or at > now + 3600:
        out["backup"] = (None, "the host's answer about the backup makes no sense")
    else:
        text = f"{clock(at, now)}, {size / GB:.1f} GB"
        if now - at > BACKUP_TOO_OLD_SECONDS:
            out["backup"] = (False, f"the newest is from {text}")
        elif size == 0 or (whole_number(before) and size * 2 < before):
            out["backup"] = (False, f"the newest ({text}) is much smaller than the one before")
        else:
            out["backup"] = (True, text)
    return out


# ---------------------------------------------------------------------------
# The 9 o'clock message

def morning_text(results: dict, disk: tuple, outages: dict, mended: list, now: float, late: bool = False) -> str:
    """disk is (up, detail) like a check: False when space is low."""
    bad, fine, unknown = [], [], []
    for key in NAMES:
        up, detail = results.get(key, (None, "not asked"))
        if up is None:
            unknown.append(f"{NAMES[key]} ({detail})")
        elif up and key == "backup":
            fine.append(f"last night's backup is there ({detail})")
        elif up:
            fine.append(f"{NAMES[key]} is up")
        elif key == "backup":
            bad.append(f"{WRONG[key]} The host says: {detail}.")
        elif key in outages and outages[key]["broken"]:
            bad += wrong_lines([key], outages, results, now)
        else:
            bad.append(f"{capital(NAMES[key])} didn't answer just now. That can be a restart; I'm still watching it.")

    servers = {k: v[0] for k, v in results.items() if is_server(k)}
    watched, answering = len(servers), sum(1 for up in servers.values() if up)
    if answering:
        fine.append(f"{answering} of {watched} game servers are up")
    broken = [k for k, up in servers.items() if up is False and k in outages and outages[k]["broken"]]
    just_now = [k for k, up in servers.items() if up is False and k not in broken]
    if broken:
        bad += wrong_lines(broken, outages, results, now)
    if just_now:
        bad.append(f"Game {servers_named([server_number(k) for k in just_now])} didn't answer just now. "
                   "That can be a restart; I'm still watching.")
    unsure = [server_number(k) for k, up in servers.items() if up is None]
    if unsure:
        unknown.append(f"game {servers_named(unsure)}")
    if watched < EXPECTED_SERVERS:
        unknown.append(f"{EXPECTED_SERVERS - watched} of the {EXPECTED_SERVERS} game servers (not on my list)")

    if disk[0] is None:
        unknown.append(f"disk space on the VPS ({disk[1]})")
    elif disk[0]:
        fine.append(disk[1])
    else:
        bad.append(f"Disk space on the VPS is low: {disk[1]}. When it is full the database stops saving. Ask the team to clear space.")

    if bad:
        lines = ["**Good morning. This needs a look:**"] + [f"- {b}" for b in bad]
        if fine:
            lines.append(capital(", ".join(fine)) + ".")
    elif unknown:
        lines = ["**Good morning. What I could check is fine.**"]
        if fine:
            lines.append(capital(", ".join(fine)) + ".")
    else:
        lines = ["**Good morning. All well.**", capital(", ".join(fine)) + "."]
    if unknown:
        lines.append("Not checked: " + "; ".join(unknown) + ".")
    lines += mended_lines(mended, now)
    if late:
        lines.append("This message is late: it couldn't be sent at 9:00.")
    text = "\n".join(lines)
    return text if len(text) <= 1990 else text[:1980] + "..."
