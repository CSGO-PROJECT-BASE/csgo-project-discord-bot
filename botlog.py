"""
Log files for the bot (added 1 October 2026).

Everything the bot does is written to a "logs" folder next to bot.py on the
bot host, so when something goes wrong the files can be sent to whoever is
helping:

    logs/bot.log      Everything: every command, every button and form, every
                      decision the bot takes (a ticket opened, a spam mute, a
                      verification result, a role given), every message it
                      posts to a log channel, and everything the bot prints.
    logs/errors.log   Only the warnings and errors, each with the full Python
                      traceback when there is one. This is the one to send
                      first.

Both files are capped. When one is full it is renamed (bot.log.1, bot.log.2
and so on) and a fresh one is started, and the oldest is thrown away, so the
logs can never fill the host's disk. Times are in UTC.

How the rest of the bot uses it:

    import botlog
    botlog.event("something ordinary happened")
    botlog.decision("tickets", "opened ticket 0042 for ...")
    botlog.problem("could not make the ticket channel", error)
    botlog.swallowed("tickets: telling the player", error)   # an error the bot carries on past

bot.py calls botlog.setup() once at the very top. Without that call (the
tests, a one-off script) the helpers still work and simply go nowhere
special, so importing this module never changes anything by itself.
"""
import logging
import logging.handlers
import os
import re
import secrets
import sys
import time
import traceback

LOG_DIR = os.getenv("BOT_LOG_DIR", "logs")
BOT_LOG = os.path.join(LOG_DIR, "bot.log")
ERROR_LOG = os.path.join(LOG_DIR, "errors.log")

# 5 MB a file, 4 older copies kept: 25 MB at most for bot.log.
BOT_LOG_BYTES = 5 * 1024 * 1024
BOT_LOG_COPIES = 4
# 2 MB a file, 3 older copies kept: 8 MB at most for errors.log.
ERROR_LOG_BYTES = 2 * 1024 * 1024
ERROR_LOG_COPIES = 3

log = logging.getLogger("cs")

_ready = False
# Printed lines that mention one of these are filed as warnings, so they also
# land in errors.log. The bot's older code reports its problems with print().
_TROUBLE = re.compile(
    r"fail|error|could not|couldn't|cannot|can't|missing|refused|exception|traceback|denied by discord|not set",
    re.IGNORECASE,
)


class _UtcFormatter(logging.Formatter):
    converter = time.gmtime


class _NotFromPrint(logging.Filter):
    """Keeps printed lines off the console handler: print already showed them."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not record.name.startswith("console")


class _Tee:
    """Stands in for sys.stdout / sys.stderr. Whatever is printed still goes
    to the console exactly as before, and each finished line is also filed in
    the log files."""

    def __init__(self, original, logger_name: str, always_trouble: bool):
        self._original = original
        self._logger = logging.getLogger(logger_name)
        self._always_trouble = always_trouble
        self._buffer = ""
        self._busy = False

    # Writes each line to the log with the time in front.
    def write(self, text):
        try:
            self._original.write(text)
        except Exception:  # noqa: BLE001 - a closed console must not stop the bot
            pass
        if self._busy or not isinstance(text, str):
            return len(text) if text else 0
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            line = line.rstrip()
            if not line:
                continue
            self._busy = True
            try:
                trouble = self._always_trouble or _TROUBLE.search(line)
                self._logger.log(logging.WARNING if trouble else logging.INFO, line)
            except Exception:  # noqa: BLE001
                pass
            finally:
                self._busy = False
        return len(text)

    def flush(self):
        try:
            self._original.flush()
        except Exception:  # noqa: BLE001
            pass

    def isatty(self):
        return False

    def __getattr__(self, name):
        return getattr(self._original, name)


def setup() -> bool:
    """Start writing the log files. Safe to call twice. Returns False when
    the logs folder could not be made (the bot then runs as before, with
    console output only)."""
    global _ready
    if _ready:
        return True
    _ready = True

    console_out = sys.stdout
    console_err = sys.stderr
    form = _UtcFormatter("%(asctime)s UTC  %(levelname)-7s  %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    console = logging.StreamHandler(console_out)
    console.setFormatter(form)
    console.addFilter(_NotFromPrint())
    root.addHandler(console)

    files_ok = True
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        everything = logging.handlers.RotatingFileHandler(
            BOT_LOG, maxBytes=BOT_LOG_BYTES, backupCount=BOT_LOG_COPIES, encoding="utf-8"
        )
        everything.setFormatter(form)
        root.addHandler(everything)

        errors = logging.handlers.RotatingFileHandler(
            ERROR_LOG, maxBytes=ERROR_LOG_BYTES, backupCount=ERROR_LOG_COPIES, encoding="utf-8"
        )
        errors.setLevel(logging.WARNING)
        errors.setFormatter(form)
        root.addHandler(errors)
    except OSError as error:
        files_ok = False
        console_out.write(f"Log files could not be started ({error!r}); carrying on with console output only.\n")

    # discord.py's own messages (reconnects, rate limits, errors inside
    # buttons, forms and background loops) come through the same handlers.
    logging.getLogger("discord").setLevel(logging.INFO)
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

    sys.stdout = _Tee(console_out, "console.print", always_trouble=False)
    sys.stderr = _Tee(console_err, "console.stderr", always_trouble=True)

    log.info("=" * 60)
    log.info("Bot starting. Log files: %s and %s", BOT_LOG, ERROR_LOG)
    return files_ok


# ---------------------------------------------------------------------------
# What the rest of the bot calls
# ---------------------------------------------------------------------------

def event(text: str) -> None:
    """Something ordinary happened."""
    log.info(text)


def decision(area: str, text: str) -> None:
    """The bot decided or did something by itself (or because staff told it
    to): a ticket opened, a mute, a role, a verification result."""
    log.info("[decision] %s: %s", area, text)


def warning(text: str) -> None:
    log.warning(text)


def problem(text: str, error: BaseException | None = None) -> None:
    """Something went wrong. With an error, its full traceback is filed."""
    if error is not None:
        log.error("%s: %r", text, error, exc_info=(type(error), error, error.__traceback__))
    else:
        log.error(text)


def swallowed(where: str, error: BaseException) -> None:
    """An error the bot deliberately carries on past (a DM to someone with
    DMs closed, a message already deleted). Filed so nothing fails silently.
    "Not found" is routine and stays out of errors.log."""
    routine = error.__class__.__name__ == "NotFound"
    log.log(logging.INFO if routine else logging.WARNING, "carried on past an error in %s: %r", where, error)


def new_reference() -> str:
    """A short code shown to the member and written beside the error in the
    log, so a screenshot of the message finds the right entry."""
    return secrets.token_hex(3).upper()


def who(user) -> str:
    """'name (id)' for a member, user, role or channel. Never raises."""
    if user is None:
        return "nobody"
    try:
        return f"{user} ({user.id})"
    except Exception:  # noqa: BLE001
        return repr(user)


def _clip(text, limit: int = 300) -> str:
    text = str(text).replace("\n", " / ")
    return text if len(text) <= limit else text[: limit - 3] + "..."


def describe_embed(embed) -> str:
    """A one-line plain text copy of a log-channel message."""
    try:
        parts = [embed.title or "(no title)"]
        if embed.description:
            parts.append(_clip(embed.description))
        for field in embed.fields:
            parts.append(f"{field.name}={_clip(field.value, 200)}")
        return " | ".join(parts)
    except Exception as error:  # noqa: BLE001
        return f"(embed could not be read: {error!r})"


def _options_text(options) -> tuple:
    """Slash command options -> ('verify approve', 'member=123 reason=...')."""
    names, values = [], []
    for option in options or []:
        if option.get("type") in (1, 2):  # a subcommand or a subcommand group
            names.append(str(option.get("name")))
            deeper_names, deeper_values = _options_text(option.get("options"))
            if deeper_names:
                names.append(deeper_names)
            if deeper_values:
                values.append(deeper_values)
        else:
            values.append(f"{option.get('name')}={_clip(option.get('value'), 200)}")
    return " ".join(names), " ".join(values)


def describe_interaction(interaction) -> str | None:
    """One line for a command, button press, menu choice or form. None for
    the things not worth a line (autocomplete lookups, pings)."""
    try:
        payload = interaction.data or {}
        kind = getattr(interaction.type, "name", str(interaction.type))
        where = f"in #{getattr(interaction.channel, 'name', None) or 'a direct message'}"
        if getattr(interaction, "guild", None) is not None:
            where += f" of {interaction.guild.name}"
        by = who(interaction.user)
        if kind == "application_command":
            names, values = _options_text(payload.get("options"))
            command = " ".join(part for part in (f"/{payload.get('name')}", names) if part)
            return f"COMMAND {command} {values}".rstrip() + f" by {by} {where}"
        if kind == "component":
            chosen = payload.get("values")
            extra = f" chose {chosen}" if chosen else ""
            return f"BUTTON {payload.get('custom_id')}{extra} by {by} {where}"
        if kind == "modal_submit":
            answers = []
            for row in payload.get("components") or []:
                for item in row.get("components") or [row.get("component") or {}]:
                    if item and "custom_id" in item:
                        answers.append(f"{item.get('custom_id')}={_clip(item.get('value'), 200)}")
            return f"FORM {payload.get('custom_id')} [{'; '.join(answers)}] by {by} {where}"
        return None
    except Exception as error:  # noqa: BLE001
        return f"INTERACTION (could not be described: {error!r})"


def format_error(error: BaseException) -> str:
    return "".join(traceback.format_exception(type(error), error, error.__traceback__))


def newest_files() -> list:
    """The current log files that exist, errors first."""
    return [path for path in (ERROR_LOG, BOT_LOG) if os.path.isfile(path) and os.path.getsize(path) > 0]


def flush() -> None:
    for handler in logging.getLogger().handlers:
        try:
            handler.flush()
        except Exception:  # noqa: BLE001
            pass
