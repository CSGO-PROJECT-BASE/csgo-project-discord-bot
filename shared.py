"""
The single top-level /cs command group. Every cog imports `cs` and either
adds commands directly to it, or creates an app_commands.Group with
parent=cs for a subcommand namespace (e.g. /cs mod ban, /cs giveaway start).

Defining this in its own module (rather than in bot.py) avoids circular
imports between bot.py and the cogs.
"""
from discord import app_commands, Interaction

cs = app_commands.Group(name="cs", description="CS:GO Project commands")


def staff_check():
    """Allows administrators OR holders of the configured staff role."""
    async def predicate(interaction: Interaction) -> bool:
        from storage import is_moderator
        if interaction.user.guild_permissions.administrator:
            return True
        if is_moderator(interaction.guild, interaction.user):
            return True
        raise app_commands.CheckFailure(
            "You need to be an administrator or hold the staff role to use this command."
        )
    return app_commands.check(predicate)


# ------------------------------------------------------------
# Deletions the audit log should not report one by one (12 Oct 2026)
# ------------------------------------------------------------
# /cs mod deletehistory can delete thousands of messages. Without this, the
# audit log channel would get a "Message Deleted" entry for every one of them.
# The job posts its own summary to the moderation log instead.
import time as _time

QUIET_DELETE_SECONDS = 300
_quiet_deletes: dict = {}


def mark_quiet_deletes(message_ids) -> None:
    """Tell logs.py not to post these deletions to the audit log."""
    now = _time.monotonic()
    for old_id, marked in list(_quiet_deletes.items()):
        if now - marked > QUIET_DELETE_SECONDS:
            del _quiet_deletes[old_id]
    for message_id in message_ids:
        _quiet_deletes[message_id] = now


def is_quiet_delete(message_id) -> bool:
    return _quiet_deletes.pop(message_id, None) is not None


# ------------------------------------------------------------
# What a ban was for, for CrossBan (17 Oct 2026)
# ------------------------------------------------------------
# cogs/crossban.py adds every ban in the server to the CrossBan shared list.
# For a right-click ban it reads the reason from Discord's audit log. A ban
# the bot makes itself leaves a note here first, so CrossBan gets the plain
# reason and the real moderator, or is told not to share it at all (the trap
# channel's hacked accounts, or /cs mod ban with crossban set to False).
BAN_NOTE_SECONDS = 120
_ban_notes: dict = {}


def note_ban(user_id, *, share: bool = True, reason=None, moderator_id=None) -> None:
    now = _time.monotonic()
    for old_id, note in list(_ban_notes.items()):
        if now - note["at"] > BAN_NOTE_SECONDS:
            del _ban_notes[old_id]
    _ban_notes[int(user_id)] = {"at": now, "share": share, "reason": reason, "moderator_id": moderator_id}


def take_ban_note(user_id):
    note = _ban_notes.pop(int(user_id), None)
    if note is not None and _time.monotonic() - note["at"] > BAN_NOTE_SECONDS:
        return None
    return note
