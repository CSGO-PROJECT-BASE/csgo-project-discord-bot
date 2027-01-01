"""
Low disk warning for the host VPS (added 23 December 2026).

WHAT THIS DOES
  * Once an hour it asks the host GET /v1/bot/disk. The host reads its drives
    when it starts and again when asked after 55 minutes, in memory only, so the answer still
    comes when the disk is completely full.
  * Drive C under 20 GB free: one private message to the owner of OUR
    Discord server (the one with the Owner role, OWNER_ROLE_ID), nobody else.
    If the bot is in no server with that role, nothing is sent (review 23 Dec:
    another server's owner must never get it). Again only if it drops under 10 GB, or once a
    week while it stays low. One line when it is fine again (back over 21 GB:
    the extra GB stops a disk sitting at 20 GB sending "low" and "fine" turn
    about).
  * Look and warn only. It never deletes anything, on the VPS or here.
  * If Discord does not take the message, nothing is marked as sent, so it is
    tried again next hour.

QUIET
  No channel, no other staff, and no figures in the bot's log (Discord
  administrators can fetch the log with /cs botlogs). The only log lines say
  that a private notice could not be sent, without what it was about.

WHAT IT NEEDS
  The new CsgoProjectHost.exe with "disk_space" in GET /v1/bot/features.
  With an older host this does nothing at all. There is no command.
"""
from __future__ import annotations

import time

import discord
from discord.ext import commands, tasks

import botlog
import host_api
from storage import OWNER_ROLE_ID, data, save_data

CHECK_EVERY_MINUTES = 60
GB = 1024 ** 3
LOW_GB = 20                 # under this: warn
VERY_LOW_GB = 10            # under this: warn again
FINE_AGAIN_GB = 21          # over this after a warning: one "fine again" line
REMIND_SECONDS = 7 * 86400  # still low a week after the last warning: warn again
DRIVE = "C"


def store() -> dict:
    section = data.setdefault("disk_warning", {})
    section.setdefault("level", "ok")      # what the owner was last told: ok, low or very_low
    section.setdefault("told_at", 0)       # when he was last warned
    return section


def drive_from(answer) -> dict | None:
    """Drive C from the host's answer, or None if the answer is not usable."""
    if not isinstance(answer, dict):
        return None
    for drive in answer.get("drives") or []:
        if not isinstance(drive, dict) or str(drive.get("drive", "")).upper() != DRIVE:
            continue
        free, total = drive.get("freeBytes"), drive.get("totalBytes")
        if isinstance(free, bool) or isinstance(total, bool):
            return None
        if not isinstance(free, int) or not isinstance(total, int) or free < 0 or total <= 0 or free > total:
            return None
        return {"free": free, "total": total, "readAt": answer.get("readAt")}
    return None


def level_of(free_bytes: int, was: str) -> str:
    gb = free_bytes / GB
    if gb < VERY_LOW_GB:
        return "very_low"
    if gb < LOW_GB:
        return "low"
    if was != "ok" and gb <= FINE_AGAIN_GB:
        return "low"                          # between 20 and 21 GB after a warning: not fine yet
    return "ok"


def decide(free_bytes: int, state: dict, now: float) -> str | None:
    """Which message to send now, if any: "low", "very_low", "remind" or "fine"."""
    was = state.get("level", "ok")
    level = level_of(free_bytes, was)
    if level == "ok":
        return "fine" if was != "ok" else None
    if was == "ok":
        return level
    if level == "very_low" and was == "low":
        return "very_low"
    if now - float(state.get("told_at") or 0) >= REMIND_SECONDS:
        return "remind"
    return None


def words(kind: str, drive: dict) -> str:
    free_gb = drive["free"] / GB
    total_gb = drive["total"] / GB
    figures = f"Drive C on the host VPS has {free_gb:.1f} GB free of {total_gb:.0f} GB."
    if kind == "fine":
        return f"Disk space is fine again. {figures}"
    head = {"low": "Low disk space on the host VPS.",
            "very_low": "VERY low disk space on the host VPS.",
            "remind": "Still low disk space on the host VPS, a week on."}[kind]
    return (f"{head} {figures}\n"
            "When it fills up, the database stops saving (on 15 December match drops were lost that way). "
            "Nothing has been deleted: ask the team to look and clear space.\n"
            "Only you get this message.")


def new_level(kind: str, drive: dict, was: str) -> str:
    if kind == "fine":
        return "ok"
    return level_of(drive["free"], was if kind == "remind" else "ok")


# The part that warns staff when the host's disk is filling up.
class DiskWarning(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._said_nobody = False

    async def cog_load(self):
        if host_api.configured():
            self.poll.start()

    async def cog_unload(self):
        self.poll.cancel()

    @tasks.loop(minutes=CHECK_EVERY_MINUTES)
    async def poll(self):
        # An error that escapes a tasks.loop stops it for good, silently.
        try:
            await self.check_once()
        except Exception as error:  # noqa: BLE001
            botlog.problem("A private owner notice check failed; trying again next hour", error)

    @poll.before_loop
    async def _wait(self):
        await self.bot.wait_until_ready()

    def owner(self):
        """The owner of our own server only: the one that has our Owner role."""
        for guild in getattr(self.bot, "guilds", []) or []:
            get_role = getattr(guild, "get_role", None)
            if get_role is None or get_role(OWNER_ROLE_ID) is None:
                continue
            owner_id = getattr(guild, "owner_id", None)
            return guild.get_member(owner_id) if owner_id else None
        return None

    async def check_once(self) -> str | None:
        """One look. Returns what was sent ("low", "very_low", "remind", "fine") or None."""
        if await host_api.has("disk_space") is not True:
            return None                       # an older host, or not known yet: nothing at all
        ok, answer, _problem = await host_api.call("GET", "disk", quiet=True)
        drive = drive_from(answer) if ok else None
        if drive is None:
            return None
        state = store()
        kind = decide(drive["free"], state, time.time())
        if kind is None:
            return None
        owner = self.owner()
        if owner is None:
            if not self._said_nobody:            # once, and never what it was about
                self._said_nobody = True
                botlog.event("A private owner notice had nobody to go to (our server or its owner not found)")
            return None
        self._said_nobody = False
        try:
            await owner.send(words(kind, drive), allowed_mentions=discord.AllowedMentions.none())
        except Exception as error:  # noqa: BLE001 - tried again next hour, nothing marked as sent
            botlog.swallowed("A private owner notice could not be sent; trying again next hour", error)
            return None
        state["level"] = new_level(kind, drive, state.get("level", "ok"))
        if kind != "fine":
            state["told_at"] = int(time.time())
        save_data(data)
        return kind


async def setup_cog(bot: commands.Bot):
    await bot.add_cog(DiskWarning(bot))
