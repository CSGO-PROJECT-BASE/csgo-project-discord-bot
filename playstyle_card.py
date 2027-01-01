"""
The Playstyle card on /cs profile: the same six-spoke radar the launcher's
profile page draws, rendered to a PNG so it can go in a Discord embed.

WHERE THE NUMBERS COME FROM
The launcher's profile page (launcher/ui/src/components/ProfileStats.tsx)
is the reference. Everything here copies it on purpose, so a player sees the
same shape in Discord as they do in the app:

  - the totals come from the Elo host's /v1/elo/matches route (its "stats"
    block: lifetime sums over elo_history), fetched in cogs/profiles.py;
  - the six figures and the fixed ceilings each spoke is measured against
    (AXIS_MAX below) are the launcher's own. If the launcher ever changes a
    ceiling, change it here too.

A figure that cannot be worked out (no rounds played yet, or no match that
ever reported a headshot) is shown as a dash and sits at the centre of its
spoke, exactly as in the launcher. Showing "HS% 0" to someone whose server
simply never sent headshots would be wrong.

Drawing uses Pillow only. The font is the launcher's, Fraunces Soft (29 Sep
2026), in fixed weights made by the launcher's tools/make_fraunces_soft.py,
and lives in assets/fonts. If it is missing the card still draws, with
Pillow's built-in font.
"""

import io
import math
import os
import threading
from collections import OrderedDict

from PIL import Image, ImageDraw, ImageFont

# --- The launcher's axis ceilings (ProfileStats.tsx, AXIS_MAX) -------------
AXIS_MAX = {
    "kills": 30,      # average kills per match; 30 is a very good map
    "adr": 120,       # average damage per round
    "kd": 2,          # 2.0 is exceptional
    "headshots": 100,
    "win_rate": 100,
    "survival": 100,
}

# --- The launcher's colours (ui/src/styles/tokens.css) ---------------------
SURFACE = (20, 26, 35)          # --surface
RULE = (38, 47, 60)             # --rule, lifted a touch so it survives Discord's scaling
ACCENT = (78, 130, 255)         # --accent
TEXT_PRIMARY = (242, 245, 249)  # --text-primary
TEXT_SECONDARY = (163, 174, 191)
TEXT_MUTED = (109, 120, 137)
TEXT_OVERLINE = (116, 128, 154)

FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "fonts")

# Drawn at 4x and shrunk to 2x at the end: Pillow does not smooth the edges of
# lines and shapes, and shrinking is what makes them clean.
DRAW_SCALE = 4
OUTPUT_SCALE = 2

# Card size in "launcher pixels" (before scaling).
CARD_W = 620
CARD_H = 370

# The same totals always draw the same picture, so the last few cards drawn
# are kept (about 100 KB each) and a repeat /cs profile of someone whose
# numbers have not changed sends the picture at once. Cards are drawn on
# worker threads, hence the lock.
CARD_CACHE_SIZE = 16
_card_cache: OrderedDict = OrderedDict()
_card_cache_lock = threading.Lock()


def _cache_key(stats: dict, scope: str):
    try:
        key = (scope, tuple(sorted((str(k), v) for k, v in stats.items())))
        hash(key)
        return key
    except (TypeError, AttributeError):
        return None  # something unusual in the totals: just draw it


def _font(name: str, size: int):
    try:
        return ImageFont.truetype(os.path.join(FONT_DIR, name), size * DRAW_SCALE)
    except OSError:
        try:
            return ImageFont.load_default(size * DRAW_SCALE)
        except TypeError:  # very old Pillow
            return ImageFont.load_default()


def _ratio(numerator, denominator):
    try:
        numerator = float(numerator)
        denominator = float(denominator)
    except (TypeError, ValueError):
        return None
    if denominator <= 0 or not math.isfinite(numerator) or not math.isfinite(denominator):
        return None
    return numerator / denominator


def _clamp01(value: float) -> float:
    return 0.0 if value < 0 else 1.0 if value > 1 else value


def _num(stats: dict, key: str) -> float:
    try:
        return float(stats.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def build_axes(stats: dict):
    """The six spokes, worked out the launcher's way.

    Returns (axes, has_headshot_data). Each axis is a dict with label (on the
    spoke), caption (under the figure), display (the figure as text) and
    fraction (0 to 1, how far out the point sits)."""
    matches = _num(stats, "matches")
    wins = _num(stats, "wins")
    losses = _num(stats, "losses")
    kills = _num(stats, "kills")
    deaths = _num(stats, "deaths")
    damage = _num(stats, "damage")
    rounds = _num(stats, "rounds")
    headshots = _num(stats, "headshots")
    headshot_matches = _num(stats, "headshotMatches")

    kills_per_match = _ratio(kills, matches)
    adr = _ratio(damage, rounds)
    kd = _ratio(kills, deaths)
    games = wins + losses
    win_rate = (wins * 100 / games) if games > 0 else None
    # You die at most once a round, so deaths are the rounds not survived.
    survival = (100 - deaths * 100 / rounds) if rounds > 0 else None
    has_headshot_data = headshot_matches > 0
    headshot_rate = (headshots * 100 / kills) if has_headshot_data and kills > 0 else None

    def axis(label, caption, value, display, ceiling):
        return {
            "label": label,
            "caption": caption,
            "display": display if value is not None else "—",
            "fraction": _clamp01(value / ceiling) if value else 0.0,
        }

    axes = [
        axis("KILLS", "Kills", kills_per_match,
             f"{kills_per_match:.1f}" if kills_per_match is not None else None, AXIS_MAX["kills"]),
        axis("ADR", "ADR", adr, f"{adr:.0f}" if adr is not None else None, AXIS_MAX["adr"]),
        axis("K/D", "K/D", kd, f"{kd:.2f}" if kd is not None else None, AXIS_MAX["kd"]),
        axis("HS%", "Headshots", headshot_rate,
             f"{round(headshot_rate)}%" if headshot_rate is not None else None, AXIS_MAX["headshots"]),
        axis("WIN%", "Win rate", win_rate,
             f"{round(win_rate)}%" if win_rate is not None else None, AXIS_MAX["win_rate"]),
        axis("SURV", "Survival", survival,
             f"{round(survival)}%" if survival is not None else None, AXIS_MAX["survival"]),
    ]
    return axes, has_headshot_data


def _s(value: float) -> int:
    """Launcher pixels to drawing pixels."""
    return int(round(value * DRAW_SCALE))


def _text_centred(draw, xy, text, font, fill, spacing_em=0.0):
    """Draw text centred on a point, with optional letter spacing (the
    launcher's small uppercase labels are tracked out by 0.08em)."""
    x, y = xy
    if not spacing_em:
        draw.text((x, y), text, font=font, fill=fill, anchor="mm")
        return
    gap = font.size * spacing_em
    widths = [draw.textlength(ch, font=font) for ch in text]
    total = sum(widths) + gap * (len(text) - 1)
    cursor = x - total / 2
    for ch, w in zip(text, widths):
        draw.text((cursor, y), ch, font=font, fill=fill, anchor="lm")
        cursor += w + gap


def render_playstyle_card(stats: dict, scope: str = "All seasons") -> bytes:
    """Draw the card and return it as PNG bytes."""
    key = _cache_key(stats, scope)
    if key is not None:
        with _card_cache_lock:
            cached = _card_cache.get(key)
            if cached is not None:
                _card_cache.move_to_end(key)
                return cached

    axes, has_headshot_data = build_axes(stats)
    matches = int(_num(stats, "matches"))

    image = Image.new("RGB", (_s(CARD_W), _s(CARD_H)), SURFACE)
    draw = ImageDraw.Draw(image)

    title_font = _font("FrauncesSoft-Display-Bold.ttf", 22)
    subtitle_font = _font("FrauncesSoft-Medium.ttf", 13)
    label_font = _font("FrauncesSoft-ExtraBold.ttf", 10)
    value_font = _font("FrauncesSoft-Display-Bold.ttf", 22)
    caption_font = _font("FrauncesSoft-ExtraBold.ttf", 11)
    note_font = _font("FrauncesSoft-Medium.ttf", 11)

    # Header: accent bar, title, subtitle -- the launcher's panel header.
    pad = 22
    draw.rectangle([_s(pad), _s(pad + 2), _s(pad + 3), _s(pad + 24)], fill=ACCENT)
    draw.text((_s(pad + 13), _s(pad + 13)), "Playstyle", font=title_font, fill=TEXT_PRIMARY, anchor="lm")
    draw.text((_s(pad), _s(pad + 42)), f"{scope}, scored maps: {matches}.",
              font=subtitle_font, fill=TEXT_MUTED, anchor="lm")

    # Radar, same geometry as the launcher (260 box, radius 92).
    cx, cy, radius = 150, 222, 92
    count = len(axes)

    def vertex(index, fraction):
        angle = index / count * math.pi * 2 - math.pi / 2
        return (_s(cx + math.cos(angle) * radius * fraction),
                _s(cy + math.sin(angle) * radius * fraction))

    line_w = max(1, DRAW_SCALE)
    for ring in (0.34, 0.67, 1.0):
        points = [vertex(i, ring) for i in range(count)]
        draw.line(points + [points[0]], fill=RULE, width=line_w, joint="curve")
    for i in range(count):
        draw.line([(_s(cx), _s(cy)), vertex(i, 1.0)], fill=RULE, width=line_w)

    # The shape: a see-through wash of the accent, then the outline and dots.
    shape = [vertex(i, axes[i]["fraction"]) for i in range(count)]
    wash = Image.new("RGBA", image.size, (0, 0, 0, 0))
    ImageDraw.Draw(wash).polygon(shape, fill=ACCENT + (46,))
    image.paste(wash, (0, 0), wash)
    draw = ImageDraw.Draw(image)
    draw.line(shape + [shape[0]], fill=ACCENT, width=2 * DRAW_SCALE, joint="curve")
    dot_r = 4 * DRAW_SCALE
    ring_w = 2 * DRAW_SCALE
    for x, y in shape:
        draw.ellipse([x - dot_r - ring_w, y - dot_r - ring_w, x + dot_r + ring_w, y + dot_r + ring_w], fill=SURFACE)
        draw.ellipse([x - dot_r, y - dot_r, x + dot_r, y + dot_r], fill=ACCENT)

    for i, axis in enumerate(axes):
        _text_centred(draw, vertex(i, 1.28), axis["label"], label_font, TEXT_SECONDARY, 0.08)

    # The figures beside the radar, three across and two down. A radar shows
    # proportion well and exact values badly, so the numbers are printed too.
    grid_left, grid_top = 318, 134
    cell_w, cell_h = 94, 86
    for i, axis in enumerate(axes):
        col, row = i % 3, i // 3
        x = grid_left + col * cell_w + cell_w / 2
        y = grid_top + row * cell_h
        draw.text((_s(x), _s(y + 18)), axis["display"], font=value_font, fill=TEXT_PRIMARY, anchor="mm")
        _text_centred(draw, (_s(x), _s(y + 46)), axis["caption"].upper(), caption_font, TEXT_OVERLINE, 0.08)

    if not has_headshot_data:
        note_x = grid_left + 12
        for n, line in enumerate(("No headshot data has been recorded for these",
                                  "matches yet, so HS% is not shown.")):
            draw.text((_s(note_x), _s(CARD_H - 50 + n * 16)), line,
                      font=note_font, fill=TEXT_MUTED, anchor="lm")

    out_size = (CARD_W * OUTPUT_SCALE, CARD_H * OUTPUT_SCALE)
    image = image.resize(out_size, Image.LANCZOS)
    buffer = io.BytesIO()
    # Plain PNG compression. optimize=True made the same picture, pixel for
    # pixel, only 0.2% smaller, and took about 50 ms longer on every card.
    image.save(buffer, format="PNG")
    png = buffer.getvalue()
    if key is not None:
        with _card_cache_lock:
            _card_cache[key] = png
            _card_cache.move_to_end(key)
            while len(_card_cache) > CARD_CACHE_SIZE:
                _card_cache.popitem(last=False)
    return png
