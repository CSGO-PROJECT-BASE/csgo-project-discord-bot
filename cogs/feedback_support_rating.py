"""
Our support rating on the website: the totals of the star ratings players give
when a ticket closes, sent when they have changed. NOT a cog: the five minute
loop in cogs/feedback.py calls it. Split out of it on 19 Dec 2026.
"""
from __future__ import annotations

from typing import Optional

import botlog
from storage import data, save_data
from cogs.feedback_common import conf
from cogs.feedback_website import ApiError, api_ready, call_api


# ---------------------------------------------------------------------------
# Our support rating on the website (17 Dec 2026)
# ---------------------------------------------------------------------------

_last_support_problem: Optional[str] = None


def support_totals() -> Optional[dict]:
    """The ticket rating totals for the website, or None before the first
    rating (or when data.json's numbers can't be read)."""
    section = data.get("ticket_ratings")
    if not isinstance(section, dict):
        return None
    try:
        count = int(section.get("count", 0))
        total = int(section.get("total", 0))
        by_star = section.get("by_star") or {}
        breakdown = {str(stars): int(by_star.get(str(stars), 0) or 0) for stars in range(1, 6)}
    except (TypeError, ValueError, AttributeError):
        return None
    if count <= 0 or not count <= total <= count * 5:
        return None
    return {"count": count, "sum": total, "breakdown": breakdown}


def _support_key(totals: dict) -> str:
    b = totals["breakdown"]
    return f"{totals['count']}/{totals['sum']}/" + ",".join(str(b[str(s)]) for s in range(1, 6))


async def send_support_rating() -> bool:
    """Sends the support rating totals to the website when they changed since
    the last send. True when they were sent."""
    global _last_support_problem
    totals = support_totals()
    if totals is None or not api_ready():
        return False
    c = conf()
    key = _support_key(totals)
    if c.get("support_sent") == key:
        return False
    try:
        await call_api("saveSupportRating", totals)
    except ApiError as error:
        # Logged once per kind of problem, not every five minutes.
        if str(error) != _last_support_problem:
            _last_support_problem = str(error)
            botlog.event(f"Feedback: the support rating could not be sent to the website yet ({error})")
        return False
    _last_support_problem = None
    c["support_sent"] = key
    save_data(data)
    botlog.decision(
        "feedback",
        f"sent the support rating to the website: {totals['sum'] / totals['count']:.2f} out of 5 "
        f"from {totals['count']} ticket ratings",
    )
    return True


def support_status_line(summary) -> str:
    """For /cs live feedback: what the website shows for our support."""
    support = summary.get("support") if isinstance(summary, dict) else None
    if isinstance(support, dict) and support.get("count"):
        return (f"Support rating on the website: {support.get('average')} out of 5 "
                f"from {support.get('count')} ticket ratings.")
    if support_totals() is None:
        return "Support rating on the website: nothing yet (no ticket has been rated)."
    return "\U0001F534 Support rating: the website isn't showing it yet. It is sent every 5 minutes."
