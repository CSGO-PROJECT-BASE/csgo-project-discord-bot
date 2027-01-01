"""
Installer help: problem reports from the installer, straight into Discord.

When an install or update fails, the installer offers the player a
"Send to the team" button. The installer sends its details file here, and the
bot posts it in a staff channel with a short reference code (for example
CS-7K4QX). The player is shown the same code, so when they ask for help in
Discord the team can find their report at once.

Nothing secret is inside the installer: this page only accepts reports and
posts them, with limits so nobody can flood the channel.

Web pages (on the bot's shared web server, see webapp.py):
  POST /v1/installer/report   the installer sends a report here
  GET  /v1/installer/help     the installer asks for the Discord invite link

Commands (staff only):
  /cs installhelp channel   pick the channel reports are posted in
  /cs installhelp invite    set the invite link the installer offers players
                            (leave it out and the bot makes a lasting one)
  /cs installhelp test      post a test report so you can see how one looks

Settings live in data.json under "installer_help".
"""
from __future__ import annotations

import io
import ipaddress
import json
import secrets
import time
from typing import Optional

import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands

from storage import data, save_data
from shared import cs, staff_check
from webapp import get_app

installhelp_group = app_commands.Group(
    name="installhelp", description="Installer problem reports", parent=cs
)

# Limits: a player might press the button a few times; a flood is refused.
PER_ADDRESS_PER_HOUR = 5
PER_INSTALL_PER_HOUR = 5
ALL_PER_HOUR = 120
MAX_BODY_BYTES = 256 * 1024
MAX_REPORT_CHARACTERS = 60000
REFERENCE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I to misread

_bot: commands.Bot | None = None
_recent: dict[str, list[float]] = {}


def _settings() -> dict:
    section = data.setdefault("installer_help", {})
    section.setdefault("channel_id", None)
    section.setdefault("invite_url", "")
    section.setdefault("reports", 0)
    return section


def _allowed(key: str, limit: int) -> bool:
    now = time.time()
    times = [t for t in _recent.get(key, []) if now - t < 3600]
    if len(times) >= limit:
        _recent[key] = times
        return False
    times.append(now)
    _recent[key] = times
    if len(_recent) > 5000:
        # Forget only what has expired; the overall count is never reset early.
        for old_key in [k for k, v in _recent.items() if not any(now - t < 3600 for t in v)]:
            del _recent[old_key]
    return True


def _address_key(address: str) -> str:
    """One key per IPv4 address, or per IPv6 block (one home or phone)."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def _field(value, limit: int) -> str:
    """A short, single-line, printable piece of text from the report."""
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    text = "".join(ch for ch in text if ch.isprintable())
    text = (text[: limit - 3] + "...") if len(text) > limit else text
    # Shown as plain text: no links, bold or pings can be slipped in.
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text))


def _reference() -> str:
    return "CS-" + "".join(secrets.choice(REFERENCE_LETTERS) for _ in range(5))


def _channel() -> discord.abc.Messageable | None:
    channel_id = _settings().get("channel_id")
    if not channel_id or _bot is None:
        return None
    return _bot.get_channel(int(channel_id))


# Posts one installer problem in the staff channel.
async def _post_report(fields: dict, report: str, reference: str) -> bool:
    channel = _channel()
    if channel is None:
        return False
    kind = fields.get("mode") or "install"
    embed = discord.Embed(
        title=f"Installer problem {reference}",
        description=_field(fields.get("summary"), 900) or "No summary was sent.",
        colour=discord.Colour.red(),
    )
    embed.add_field(name="What it was doing", value=_field(fields.get("stage"), 200) or "Unknown", inline=False)
    embed.add_field(name="Job", value=_field(kind, 20), inline=True)
    embed.add_field(name="Installer", value=_field(fields.get("installerVersion"), 16) or "?", inline=True)
    embed.add_field(name="Windows", value=_field(fields.get("windows"), 40) or "?", inline=True)
    country = _field(fields.get("country"), 2)
    if country:
        embed.add_field(name="Country", value=country, inline=True)
    embed.set_footer(text="The full details file is attached. The player was given the reference above.")
    attachment = discord.File(io.BytesIO(report.encode("utf-8", "replace")), filename=f"{reference}.txt")
    try:
        await channel.send(embed=embed, file=attachment, allowed_mentions=discord.AllowedMentions.none())
        return True
    except discord.HTTPException:
        return False


# Takes the problem report the installer sends, with a limit for each address.
async def handle_report(request: web.Request) -> web.Response:
    address = _address_key(request.remote or "unknown")
    if request.content_length is None or request.content_length > MAX_BODY_BYTES:
        return web.json_response({"ok": False, "error": "too big"}, status=413)
    try:
        body = await request.read()
        fields = json.loads(body.decode("utf-8", "replace"))
    except (json.JSONDecodeError, ValueError):
        return web.json_response({"ok": False, "error": "bad request"}, status=400)
    if not isinstance(fields, dict):
        return web.json_response({"ok": False, "error": "bad request"}, status=400)
    report = str(fields.get("report") or "")
    if not report.strip():
        return web.json_response({"ok": False, "error": "empty report"}, status=400)
    if len(report) > MAX_REPORT_CHARACTERS:
        half = MAX_REPORT_CHARACTERS // 2
        report = report[:half] + "\n\n[... the middle was cut to keep the file small ...]\n\n" + report[-half:]
    install_id = _field(fields.get("installId"), 32)
    if (not _allowed("address:" + address, PER_ADDRESS_PER_HOUR)
            or (install_id and not _allowed("install:" + install_id, PER_INSTALL_PER_HOUR))
            or not _allowed("all", ALL_PER_HOUR)):
        return web.json_response({"ok": False, "error": "too many reports, try again later"}, status=429)
    if _channel() is None:
        return web.json_response({"ok": False, "error": "not set up"}, status=503)
    reference = _reference()
    if not await _post_report(fields, report, reference):
        return web.json_response({"ok": False, "error": "could not post"}, status=502)
    settings = _settings()
    settings["reports"] = int(settings.get("reports") or 0) + 1
    save_data(data)
    return web.json_response({"ok": True, "reference": reference})


async def handle_help(request: web.Request) -> web.Response:
    settings = _settings()
    return web.json_response({
        "ok": True,
        "discordInvite": settings.get("invite_url") or "",
        "acceptingReports": _channel() is not None,
    })


# The part that takes problem reports from the installer.
class InstallerHelp(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @installhelp_group.command(name="channel", description="Channel for installer reports")
    @app_commands.describe(channel="A staff-only channel")
    @staff_check()
    async def channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        _settings()["channel_id"] = channel.id
        save_data(data)
        await interaction.response.send_message(
            f"Installer problem reports will be posted in {channel.mention}. "
            "Use `/cs installhelp test` to see how one looks.", ephemeral=True)

    # Command: sets the invite the installer shows.
    @installhelp_group.command(name="invite", description="Invite the installer offers")
    @app_commands.describe(url="Invite link (empty = bot makes one)")
    @staff_check()
    async def invite(self, interaction: discord.Interaction, url: Optional[str] = None):
        if url:
            url = url.strip()
            if not (url.startswith("https://discord.gg/") or url.startswith("https://discord.com/invite/")):
                await interaction.response.send_message(
                    "That does not look like a Discord invite. It should start with https://discord.gg/",
                    ephemeral=True)
                return
        else:
            guild = interaction.guild
            target = (guild.system_channel or guild.rules_channel) if guild is not None else None
            if target is None and guild is not None:
                target = next((c for c in guild.text_channels
                               if c.permissions_for(guild.me).create_instant_invite), None)
            if target is None:
                await interaction.response.send_message(
                    "I could not find a channel I may make invites in. Give the link yourself: "
                    "`/cs installhelp invite url:https://discord.gg/...`", ephemeral=True)
                return
            try:
                made = await target.create_invite(max_age=0, max_uses=0, unique=False,
                                                  reason="Invite offered by the installer's help button")
            except discord.HTTPException:
                await interaction.response.send_message(
                    "Discord would not let me make an invite. Give the link yourself: "
                    "`/cs installhelp invite url:https://discord.gg/...`", ephemeral=True)
                return
            url = made.url
        _settings()["invite_url"] = url
        save_data(data)
        await interaction.response.send_message(
            f"The installer's \"Get help on Discord\" button now opens {url}", ephemeral=True)

    @installhelp_group.command(name="test", description="Post a test report")
    @staff_check()
    async def test(self, interaction: discord.Interaction):
        reference = _reference()
        ok = await _post_report(
            {"summary": "This is a test report. Nothing is wrong.", "stage": "Testing the report button",
             "mode": "install", "installerVersion": "test", "windows": "10.0.19045", "country": "GB"},
            "CS:GO Project Installer - details file\n\nThis is a test report.\n", reference)
        await interaction.response.send_message(
            f"Test report {reference} posted." if ok else
            "Could not post. Set the channel with `/cs installhelp channel` first, and check the bot can "
            "send messages and files there.", ephemeral=True)


async def setup_cog(bot: commands.Bot):
    global _bot
    _bot = bot
    cog = InstallerHelp(bot)
    await bot.add_cog(cog)
    for command in installhelp_group.walk_commands():
        command.binding = cog
    app = get_app()
    app.router.add_post("/v1/installer/report", handle_report)
    app.router.add_get("/v1/installer/help", handle_help)
