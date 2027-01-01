"""
The league times board and the team hours it is made from: what the
league-times channel says, and how a player's hours are written. NOT a cog.
Split out of cogs/league.py on 19 Dec 2026.
"""
from __future__ import annotations

import datetime
import math

from cogs.league_common import clean_name

DAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


# ---------------------------------------------------------------------------
# Hours (no Discord needed, so they can be tested)
# ---------------------------------------------------------------------------

def team_hour_set(blocks) -> set:
    """The launcher's weekly blocks (day 0 = Sunday, minutes from 00:00 UTC)
    as hours of the week, 0 = Sunday 00:00 UTC ... 167."""
    hours = set()
    for block in blocks or []:
        try:
            day, start, end = int(block["day"]), int(block["start"]), int(block["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 <= day <= 6 or end <= start:
            continue
        for hour in range(max(0, start // 60), min(24, math.ceil(end / 60))):
            hours.add(day * 24 + hour)
    return hours


def upcoming_windows(team_hours: dict, now_utc: datetime.datetime, min_teams: int = 2, days: int = 7) -> list:
    """Stretches in the next `days` days when at least `min_teams` teams can
    play. team_hours: name -> set from team_hour_set. Returns
    [(start unix, end unix, [names])], soonest first."""
    start = now_utc.replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1)
    windows = []
    current = None
    for step in range(days * 24):
        at = start + datetime.timedelta(hours=step)
        hour_of_week = ((at.weekday() + 1) % 7) * 24 + at.hour
        names = sorted(name for name, hours in team_hours.items() if hour_of_week in hours)
        if len(names) >= min_teams:
            if current is not None and current[2] == names:
                current[1] = int(at.timestamp()) + 3600
            else:
                current = [int(at.timestamp()), int(at.timestamp()) + 3600, names]
                windows.append(current)
        else:
            current = None
    return [tuple(w) for w in windows]


def player_hours_text(entry: dict, today_utc: datetime.datetime) -> str:
    """One player's answer, with the times as Discord times so each reader
    sees them in their own time zone."""
    days = ", ".join(DAY_SHORT[d] for d in sorted(set(entry.get("days") or [])) if 0 <= d <= 6)
    midnight = today_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    offset = float(entry.get("utc_offset") or 0)
    start = midnight + datetime.timedelta(hours=int(entry.get("from") or 0) - offset)
    span = (int(entry.get("to") or 0) - int(entry.get("from") or 0)) % 24 or 24
    end = start + datetime.timedelta(hours=span)
    return f"{days}, <t:{int(start.timestamp())}:t> to <t:{int(end.timestamp())}:t>"


# Discord refuses a message over 2,000 characters (2 Nov 2026: the board grew
# past that once enough teams had set hours, and every update failed). The
# board is built to fit, leaving a little room to spare.
BOARD_LIMIT = 1950


def board_text(teams: list, now_utc: datetime.datetime) -> str:
    """The league-times board. teams: the feed's team list. Always fits in one
    Discord message: when there is too much, the later match times and the
    teams at the end of the list are left off, with a line saying how many."""
    hours = {}
    for team in teams:
        name = clean_name(team.get("name"))
        hours[name] = team_hour_set(team.get("availability"))
    head = [
        "\U0001F3C6 **When you can get a League match**",
        "Every time below is shown in your own time zone. A line means two or more teams say they can play "
        "then, so a search is likely to find a match.",
        "",
    ]
    foot = [
        "",
        "Team owners and managers set these hours in the launcher: Team page, Availability tab.",
        "Want a ping when a team starts searching? Get the **League** role in the set-roles channel.",
    ]
    # Room for a "more" line in each part, so adding one never tips it over.
    spare = 2 * 60

    def size(lines):
        return len("\n".join(lines))

    lines = list(head)
    windows = upcoming_windows(hours, now_utc)
    if windows:
        shown = 0
        for start, end, names in windows[:12]:
            line = f"<t:{start}:F> to <t:{end}:t>: {', '.join(names)}"
            # The match times get at most about half the room, so the teams' own
            # hours always show too.
            if size(lines + [line]) > size(head) + BOARD_LIMIT // 2 or \
                    size(lines + [line] + foot) + spare > BOARD_LIMIT:
                break
            lines.append(line)
            shown += 1
        if len(windows) > shown:
            lines.append(f"and {len(windows) - shown} more later in the week.")
    else:
        lines.append("No two teams have hours that overlap in the next seven days yet.")
    lines += ["", "**Each team's next hours**"]
    unset = []
    left_off = 0
    for name in sorted(hours, key=str.lower)[:40]:
        own = upcoming_windows({name: hours[name]}, now_utc, min_teams=1)
        if not own:
            unset.append(name)
            continue
        line = f"**{name}**: " + "; ".join(f"<t:{s}:f> to <t:{e}:t>" for s, e, _n in own[:3])
        if left_off or size(lines + [line] + foot) + spare > BOARD_LIMIT:
            left_off += 1
            continue
        lines.append(line)
    left_off += max(0, len(hours) - 40)
    if unset:
        line = "No hours set yet: " + ", ".join(unset) + "."
        if size(lines + [line] + foot) + spare > BOARD_LIMIT:
            line = f"{len(unset)} more teams have not set their hours yet."
        lines.append(line)
    if left_off:
        lines.append(f"and {left_off} more teams. Their hours are on their Team page in the launcher.")
    text = "\n".join(lines + foot)
    if len(text) > BOARD_LIMIT:  # only with very long team names; never sent over the limit
        text = text[:BOARD_LIMIT - 15].rsplit("\n", 1)[0] + "\n(cut short)"
    return text
