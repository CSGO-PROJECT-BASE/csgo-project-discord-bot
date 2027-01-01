"""
The "when to play" picture (added 4 October 2026).

Draws the week as a grid: seven rows (Monday to Sunday), 24 columns (the hours
of the day, UK time). The brighter a square, the more players are usually
online at that hour. The numbers are the host's own (the same sum as the
owners' dashboard): the average players online for each hour of the week over
the last four weeks.

Pillow only, in the launcher's colours and font, like playstyle_card.py. If
the font files are missing it still draws, with Pillow's built-in font.

Also here, because they belong with the grid and need no Discord:
  best_windows(grid)   the busiest three-hour stretch of each of the busiest days
"""
from __future__ import annotations

import io
import os

from PIL import Image, ImageDraw, ImageFont

SURFACE = (20, 26, 35)
ACCENT = (78, 130, 255)

# Quiet to busy, copied from the dashboard's ramp(): where along the scale,
# and the colour there. Keep the two the same if either changes.
RAMP = (
    (0.0, (21, 27, 37)),
    (0.35, (31, 53, 102)),
    (0.7, (58, 103, 217)),
    (1.0, (157, 186, 255)),
)
TEXT_PRIMARY = (242, 245, 249)
TEXT_SECONDARY = (163, 174, 191)
TEXT_MUTED = (109, 120, 137)

FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "fonts")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

SCALE = 2  # drawn at twice the size so it stays sharp when Discord shrinks it


def _font(name: str, size: int):
    try:
        return ImageFont.truetype(os.path.join(FONT_DIR, name), size)
    except OSError:
        try:
            return ImageFont.load_default(size)
        except TypeError:  # older Pillow: one fixed size
            return ImageFont.load_default()


def clean_grid(grid) -> list:
    """Seven lists of 24 numbers, whatever was handed in."""
    out = []
    for d in range(7):
        row = grid[d] if isinstance(grid, list) and d < len(grid) and isinstance(grid[d], list) else []
        line = []
        for h in range(24):
            try:
                line.append(max(0.0, float(row[h])))
            except (IndexError, TypeError, ValueError):
                line.append(0.0)
        out.append(line)
    return out


def has_numbers(grid) -> bool:
    return any(value > 0 for row in clean_grid(grid) for value in row)


def best_windows(grid, days: int = 3, hours: int = 3) -> list:
    """The busiest `hours`-long stretch of each day, for the `days` busiest
    days. Each item is (weekday 0=Monday, start hour, average players)."""
    g = clean_grid(grid)
    found = []
    for d in range(7):
        best_start, best_sum = 0, -1.0
        for start in range(0, 24 - hours + 1):
            total = sum(g[d][start:start + hours])
            if total > best_sum:
                best_start, best_sum = start, total
        if best_sum > 0:
            found.append((d, best_start, best_sum / hours))
    found.sort(key=lambda item: item[2], reverse=True)
    return found[:days]


def ramp(share: float):
    """The colour for a square, 0 = nobody, 1 = the busiest hour of the week."""
    share = min(1.0, max(0.0, share))
    for i in range(1, len(RAMP)):
        if share <= RAMP[i][0]:
            (a_at, a), (b_at, b) = RAMP[i - 1], RAMP[i]
            t = (share - a_at) / (b_at - a_at)
            return tuple(int(round(a[k] + (b[k] - a[k]) * t)) for k in range(3))
    return RAMP[-1][1]


def render(grid) -> bytes:
    """The picture as PNG bytes."""
    g = clean_grid(grid)
    top = max((value for row in g for value in row), default=0.0)

    s = SCALE
    cell, gap = 30 * s, 4 * s
    left, head = 70 * s, 96 * s
    width = left + 24 * (cell + gap) + 24 * s
    height = head + 7 * (cell + gap) + 54 * s

    image = Image.new("RGB", (width, height), SURFACE)
    draw = ImageDraw.Draw(image)
    title = _font("FrauncesSoft-Display-Bold.ttf", 26 * s)
    body = _font("FrauncesSoft-Medium.ttf", 14 * s)
    small = _font("FrauncesSoft-Medium.ttf", 12 * s)

    draw.text((24 * s, 18 * s), "When players are usually on", font=title, fill=TEXT_PRIMARY)
    draw.text((24 * s, 54 * s), "UK time. The last four weeks. Brighter means more players online.",
              font=body, fill=TEXT_SECONDARY)

    for h in range(0, 24, 3):
        x = left + h * (cell + gap)
        draw.text((x, head - 20 * s), f"{h:02d}:00", font=small, fill=TEXT_MUTED)

    for d in range(7):
        y = head + d * (cell + gap)
        draw.text((24 * s, y + 7 * s), DAY_SHORT[d], font=body, fill=TEXT_SECONDARY)
        for h in range(24):
            x = left + h * (cell + gap)
            share = (g[d][h] / top) if top > 0 else 0.0
            draw.rounded_rectangle((x, y, x + cell, y + cell), radius=6 * s, fill=ramp(share))

    # The key along the bottom: quiet to busy.
    key_y = head + 7 * (cell + gap) + 14 * s
    draw.text((left, key_y + 2 * s), "Quiet", font=small, fill=TEXT_MUTED)
    for step in range(6):
        x = left + 48 * s + step * (22 * s)
        draw.rounded_rectangle((x, key_y, x + 18 * s, key_y + 18 * s), radius=4 * s,
                               fill=ramp((step + 1) / 6))
    draw.text((left + 48 * s + 6 * 22 * s + 4 * s, key_y + 2 * s), "Busy", font=small, fill=TEXT_MUTED)

    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()
