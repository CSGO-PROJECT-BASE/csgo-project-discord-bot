"""
The support star rating: reading the stars somebody typed, adding them up and
the line that shows the average. NOT a cog. The DM that asks a player for
stars is in cogs/ticket_rating_dm.py. Split out of cogs/tickets.py on
19 Dec 2026.
"""
import re

import botlog
from storage import data, save_data

_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


def ratings() -> dict:
    """The support rating section of data.json, made on first use."""
    section = data.setdefault("ticket_ratings", {})
    section.setdefault("count", 0)
    section.setdefault("total", 0)
    section.setdefault("by_star", {})
    section.setdefault("pending", {})
    return section


def parse_stars(text) -> int | None:
    """What a player typed in the stars box, as a whole number from 1 to 5.
    Takes "5", "5/5", "4 stars", "four" and star symbols. None when it
    cannot be read or is out of range."""
    text = (text or "").strip().lower()
    if not text:
        return None
    symbols = sum(text.count(symbol) for symbol in "⭐★🌟")
    if symbols:
        return symbols if 1 <= symbols <= 5 else None
    number = re.search(r"\d+", text)
    if number:
        value = int(number.group())
        return value if 1 <= value <= 5 else None
    for word, value in _NUMBER_WORDS.items():
        if re.search(rf"\b{word}\b", text):
            return value
    return None


def stars_text(stars: int) -> str:
    stars = max(0, min(5, int(stars)))
    return "★" * stars + "☆" * (5 - stars)


def rating_line() -> str | None:
    """"★★★★☆ 4.3 out of 5 from 27 ratings", or None before the first one."""
    section = ratings()
    count = section["count"]
    if not count:
        return None
    average = section["total"] / count
    # Halves round up (4.5 shows five stars); Python's round() would make it four.
    return f"{stars_text(int(average + 0.5))} {average:.1f} out of 5 from {count} rating{'s' if count != 1 else ''}"


def record_rating(ticket: dict, member, stars: int, how: str) -> None:
    section = ratings()
    section["count"] += 1
    section["total"] += stars
    section["by_star"][str(stars)] = section["by_star"].get(str(stars), 0) + 1
    save_data(data)
    botlog.decision(
        "tickets",
        f"{botlog.who(member)} rated the support on ticket #{ticket.get('number', 0):04d} {stars} out of 5 ({how}); "
        f"the average is now {section['total'] / section['count']:.2f} from {section['count']}",
    )
