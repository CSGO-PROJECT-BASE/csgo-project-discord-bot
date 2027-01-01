"""
Checking a social media post for the social post reward (18 Nov 2026).

Used by cogs/social_rewards.py. Everything a bot can find out about a post for
free, without signing in anywhere:

  TikTok     The post's time is inside its id (the top 32 bits are the second
             it was made). tiktok.com/oembed used to give the caption and the
             account name too, but since about November 2026 it only sends the
             video player back, so TikTok posts usually go to staff to check
             by eye (21 Nov 2026). A short share link (vm.tiktok.com) is
             followed first, and TikTok's own answer says which account the
             post is on, so a post on someone else's account is still refused
             straight away.
  YouTube    youtube.com/oembed gives the title and the channel. With a
             YOUTUBE_API_KEY in .env (free from Google Cloud), the
             description and the upload time are read too.
  X          publish.twitter.com/oembed gives the text and the account. The
             time is inside the post's id.
  Instagram  Instagram has no free way in, so the time comes from the post's
             code and the rest goes to staff to check by eye.

Nothing here needs Discord, so it is tested on its own (tests/test_social_rewards.py).
"""
from __future__ import annotations

import calendar
import html
import os
import re
import time
from urllib.parse import quote, urlparse, parse_qs

import aiohttp

import botlog

SITES = ("tiktok", "youtube", "x", "instagram")
SITE_NAMES = {"tiktok": "TikTok", "youtube": "YouTube", "x": "X (Twitter)", "instagram": "Instagram"}

HASHTAG = "#csgoproject"
# A post made for a reward is an advert under UK rules, and the label has to
# be easy to see: at the very start. These count as that label when they are
# among the first few words of the caption (or the title, on YouTube).
AD_LABELS = {"ad", "#ad", "advert", "#advert", "#advertisement", "advertisement", "#paidpartnership"}
AD_LABEL_WITHIN_WORDS = 3
# How old a post may be when it is claimed.
MAX_POST_AGE_SECONDS = 24 * 3600

YOUTUBE_API_KEY = (os.getenv("YOUTUBE_API_KEY") or "").strip()
TIMEOUT = aiohttp.ClientTimeout(total=15)
USER_AGENT = "Mozilla/5.0 (compatible; CsgoProjectBot/1.0; +https://example.com)"

_ID_DIGITS = re.compile(r"^\d{8,25}$")
_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_IG_CODE = re.compile(r"^[A-Za-z0-9_-]{5,40}$")
_HANDLE = re.compile(r"^[A-Za-z0-9._-]{1,60}$")


# ----------------------------------------------------------------------------
# Links
# ----------------------------------------------------------------------------

def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_short_tiktok(url: str) -> bool:
    """vm.tiktok.com/xxxx and tiktok.com/t/xxxx links only say where the post
    is after following them."""
    host = _host(url)
    path = urlparse(url).path
    return host in ("vm.tiktok.com", "vt.tiktok.com") or (host.endswith("tiktok.com") and path.startswith("/t/"))


def parse_post_url(url: str):
    """(site, post id, tidy link) for a link to one post, else None."""
    url = (url or "").strip().strip("<>")
    if not url:
        return None
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    parsed = urlparse(url)
    host = _host(url)
    parts = [p for p in parsed.path.split("/") if p]

    if host.endswith("tiktok.com"):
        # tiktok.com/@name/video/<id> or /photo/<id>
        for kind in ("video", "photo"):
            if kind in parts:
                i = parts.index(kind)
                if i + 1 < len(parts) and _ID_DIGITS.match(parts[i + 1]):
                    user = parts[i - 1] if i > 0 and parts[i - 1].startswith("@") else "@_"
                    return "tiktok", parts[i + 1], f"https://www.tiktok.com/{user}/{kind}/{parts[i + 1]}"
        return None

    if host in ("youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"):
        video = ""
        if host == "youtu.be" and parts:
            video = parts[0]
        elif parts[:1] == ["shorts"] and len(parts) > 1:
            video = parts[1]
        elif parts[:1] == ["watch"]:
            video = (parse_qs(parsed.query).get("v") or [""])[0]
        elif parts[:1] == ["live"] and len(parts) > 1:
            video = parts[1]
        if _YT_ID.match(video or ""):
            return "youtube", video, f"https://www.youtube.com/shorts/{video}"
        return None

    if host in ("x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com"):
        if "status" in parts:
            i = parts.index("status")
            if i + 1 < len(parts) and _ID_DIGITS.match(parts[i + 1]) and i > 0:
                return "x", parts[i + 1], f"https://x.com/{parts[i - 1]}/status/{parts[i + 1]}"
        return None

    if host in ("instagram.com", "m.instagram.com"):
        for kind in ("p", "reel", "reels", "tv"):
            if kind in parts:
                i = parts.index(kind)
                if i + 1 < len(parts) and _IG_CODE.match(parts[i + 1]):
                    code = parts[i + 1]
                    return "instagram", code, f"https://www.instagram.com/p/{code}/"
        return None
    return None


def tiktok_link_account(url: str) -> str:
    """The account name in a full TikTok post link (tiktok.com/@name/video/..),
    in clean_handle form, or "" when the link has none."""
    try:
        parts = [p for p in urlparse(url or "").path.split("/") if p]
    except ValueError:
        return ""
    for part in parts:
        if part.startswith("@") and part != "@_":
            return clean_handle("tiktok", part)
    return ""


def post_ref(site: str, post_id: str) -> str:
    """The one reference for a post, used by the bot, the host and the
    website: letters, digits and - only, at most 64 long."""
    clean = re.sub(r"[^A-Za-z0-9_-]", "", post_id)[:48]
    return f"social-{site}-{clean}"


# ----------------------------------------------------------------------------
# When a post was made, from its id
# ----------------------------------------------------------------------------

def tiktok_time(post_id: str) -> int:
    try:
        return int(post_id) >> 32
    except ValueError:
        return 0


def x_time(post_id: str) -> int:
    try:
        return ((int(post_id) >> 22) + 1288834974657) // 1000
    except ValueError:
        return 0


_IG_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def instagram_time(code: str) -> int:
    """Instagram's post codes are its media ids written in base 64; the top
    bits of the id are milliseconds since Instagram's own start date. Only the
    first 11 characters are the id (longer codes carry extra after it)."""
    number = 0
    for ch in code[:11]:
        index = _IG_ALPHABET.find(ch)
        if index < 0:
            return 0
        number = number * 64 + index
    seconds = ((number >> 23) + 1314220021721) // 1000
    # Old or odd codes give nonsense; only trust a believable answer.
    return seconds if 1500000000 < seconds < time.time() + 3600 else 0


def post_time(site: str, post_id: str) -> int:
    if site == "tiktok":
        return tiktok_time(post_id)
    if site == "x":
        return x_time(post_id)
    if site == "instagram":
        return instagram_time(post_id)
    return 0


# ----------------------------------------------------------------------------
# Accounts
# ----------------------------------------------------------------------------

def clean_handle(site: str, text: str) -> str:
    """The account name a player typed or pasted (a name, @name or a link to
    the profile), in the form posts are compared with. "" when it can't be one."""
    text = (text or "").strip().strip("<>")
    if not text:
        return ""
    looks_like_link = "/" in text or text.lower().startswith(("http", "www."))
    if looks_like_link:
        url = text if re.match(r"^https?://", text, re.IGNORECASE) else "https://" + text
        parts = [p for p in urlparse(url).path.split("/") if p]
        if site == "youtube":
            if parts and parts[0].startswith("@"):
                text = parts[0]
            elif len(parts) > 1 and parts[0] in ("channel", "c", "user"):
                text = parts[1] if parts[0] == "channel" else "@" + parts[1]
            else:
                return ""
        else:
            if not parts:
                return ""
            text = parts[0]
    if site == "youtube":
        if text.startswith("UC") and len(text) == 24 and _HANDLE.match(text):
            return text  # a channel id keeps its capitals
        text = "@" + text.lstrip("@")
        return text.lower() if _HANDLE.match(text[1:]) else ""
    text = text.lstrip("@").lower()
    return text if _HANDLE.match(text) else ""


def show_handle(site: str, handle: str) -> str:
    if site == "youtube":
        return handle
    return "@" + handle


# ----------------------------------------------------------------------------
# Captions
# ----------------------------------------------------------------------------

def _words(text: str) -> list:
    # Emoji and punctuation in front of the first word are ignored.
    return re.findall(r"#?[A-Za-z0-9_]+", text or "")


def has_hashtag(text: str) -> bool:
    return re.search(r"(?<![A-Za-z0-9_])#csgoproject(?![A-Za-z0-9_])", text or "", re.IGNORECASE) is not None


def has_ad_label(text: str) -> bool:
    words = [w.lower() for w in _words(text)[:AD_LABEL_WITHIN_WORDS]]
    return any(w in AD_LABELS for w in words)


# ----------------------------------------------------------------------------
# Reading a post
# ----------------------------------------------------------------------------

class PostInfo:
    """What could be read about one post."""

    def __init__(self, site: str, post_id: str, url: str):
        self.site = site
        self.post_id = post_id
        self.url = url
        self.text = ""          # caption, or title plus description
        self.author = ""        # in clean_handle form, "" when unknown
        self.author_shown = ""  # as the site shows it
        self.posted_at = post_time(site, post_id)
        self.read = False       # True when the site said who posted it or what it says
        self.problem = ""       # why it could not be read


def _strip_tags(markup: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", markup or "", flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return html.unescape(re.sub(r"[ \t]+", " ", text)).strip()


TIKTOK_NO_DETAILS = ("TikTok only sends bots the video player now, not the caption or who posted it, "
                     "so staff check it by eye.")


def apply_tiktok(info: PostInfo, answer: dict) -> None:
    """Only counts as read when TikTok said who posted it or gave the caption.
    Since about November 2026 TikTok's answer has neither (just the player), and
    treating that as read told every player their caption was wrong."""
    info.text = str(answer.get("title") or "")
    unique = str(answer.get("author_unique_id") or "")
    if not unique:
        author_url = str(answer.get("author_url") or "")
        unique = author_url.rstrip("/").rsplit("/", 1)[-1] if "/@" in author_url else ""
    info.author = clean_handle("tiktok", unique)
    info.author_shown = "@" + unique.lstrip("@") if unique else str(answer.get("author_name") or "")
    info.read = bool(info.author and info.text)
    if not info.read:
        info.problem = TIKTOK_NO_DETAILS


def apply_youtube(info: PostInfo, answer: dict) -> None:
    info.text = str(answer.get("title") or "")
    author_url = str(answer.get("author_url") or "")
    info.author = clean_handle("youtube", author_url) if author_url else ""
    info.author_shown = str(answer.get("author_name") or "")
    info.read = bool(info.author and info.text)


def apply_youtube_api(info: PostInfo, answer: dict) -> None:
    items = answer.get("items") or []
    if not items:
        return
    snippet = items[0].get("snippet") or {}
    title = str(snippet.get("title") or "")
    description = str(snippet.get("description") or "")
    info.text = (title + "\n" + description).strip()
    published = str(snippet.get("publishedAt") or "")
    try:
        info.posted_at = calendar.timegm(time.strptime(published[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        pass
    info.youtube_channel_id = str(snippet.get("channelId") or "")


def apply_x(info: PostInfo, answer: dict) -> None:
    markup = str(answer.get("html") or "")
    # The post's text is in the first <p> of the blockquote.
    match = re.search(r"<p[^>]*>(.*?)</p>", markup, re.IGNORECASE | re.DOTALL)
    info.text = _strip_tags(match.group(1) if match else markup)
    author_url = str(answer.get("author_url") or "")
    name = author_url.rstrip("/").rsplit("/", 1)[-1] if author_url else ""
    info.author = clean_handle("x", name)
    info.author_shown = "@" + name if name else str(answer.get("author_name") or "")
    info.read = bool(info.author and info.text)


async def _get_json(session: aiohttp.ClientSession, url: str):
    async with session.get(url, headers={"User-Agent": USER_AGENT}) as response:
        if response.status != 200:
            return None, f"answered {response.status}"
        try:
            return await response.json(content_type=None), ""
        except Exception:  # noqa: BLE001
            return None, "did not answer with readable data"


async def resolve_short_link(url: str) -> str:
    """Where a short TikTok link goes, or "" when it can't be followed."""
    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
            async with session.get(url, headers={"User-Agent": USER_AGENT}, allow_redirects=True) as response:
                return str(response.url)
    except Exception as error:  # noqa: BLE001
        botlog.swallowed("social_check: following a short TikTok link", error)
        return ""


async def read_post(site: str, post_id: str, url: str) -> PostInfo:
    """Everything that can be read about one post. Never raises."""
    info = PostInfo(site, post_id, url)
    if site == "instagram":
        info.problem = "Instagram doesn't let bots read posts, so staff check these by eye."
        return info
    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
            if site == "tiktok":
                answer, problem = await _get_json(session, "https://www.tiktok.com/oembed?url=" + quote(url, safe=""))
                if answer:
                    apply_tiktok(info, answer)
            elif site == "youtube":
                answer, problem = await _get_json(
                    session, "https://www.youtube.com/oembed?format=json&url=" + quote(url, safe=""))
                if answer:
                    apply_youtube(info, answer)
                    if YOUTUBE_API_KEY:
                        extra, _ = await _get_json(
                            session,
                            "https://www.googleapis.com/youtube/v3/videos?part=snippet&id="
                            + quote(post_id, safe="") + "&key=" + quote(YOUTUBE_API_KEY, safe=""))
                        if extra:
                            apply_youtube_api(info, extra)
            else:
                answer, problem = await _get_json(
                    session, "https://publish.twitter.com/oembed?omit_script=1&dnt=1&url=" + quote(url, safe=""))
                if answer:
                    apply_x(info, answer)
            if not info.read and not info.problem:
                if answer:
                    info.problem = (f"{SITE_NAMES[site]} didn't say who posted it or what it says, "
                                    "so staff check it by eye.")
                else:
                    info.problem = (f"{SITE_NAMES[site]} {problem or 'gave nothing back'}. "
                                    "The post may be private or deleted.")
    except Exception as error:  # noqa: BLE001
        botlog.swallowed(f"social_check: reading a {site} post", error)
        info.problem = f"Couldn't reach {SITE_NAMES[site]} just now."
    return info


# ----------------------------------------------------------------------------
# The checks
# ----------------------------------------------------------------------------

def check_post(info: PostInfo, linked_handle: str, now: float | None = None) -> list:
    """What is wrong with a post that could be read, as sentences for the
    player. An empty list means it passes."""
    now = time.time() if now is None else now
    wrong = []
    if info.author and linked_handle:
        same = info.author == linked_handle
        if info.site == "youtube" and not same:
            same = getattr(info, "youtube_channel_id", "") == linked_handle
        if not same:
            wrong.append(f"It was posted by {info.author_shown or info.author}, not by your linked "
                         f"{SITE_NAMES[info.site]} account {show_handle(info.site, linked_handle)}.")
    elif not info.author:
        wrong.append(f"{SITE_NAMES[info.site]} didn't say who posted it.")
    if not has_hashtag(info.text):
        where = "title or description" if info.site == "youtube" else "caption"
        wrong.append(f"The {where} doesn't have {HASHTAG}.")
    if not has_ad_label(info.text):
        where = "title" if info.site == "youtube" and not YOUTUBE_API_KEY else "caption"
        wrong.append(f"The {where} must start with **#ad** (or Ad). UK rules say a post made for a reward is an "
                     "advert and has to say so at the start.")
    if info.posted_at:
        if now - info.posted_at > MAX_POST_AGE_SECONDS:
            wrong.append("It was posted more than 24 hours ago. Only new posts count.")
    return wrong
