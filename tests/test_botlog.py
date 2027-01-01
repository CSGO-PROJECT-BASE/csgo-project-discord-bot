"""1 Oct 2026. The log files: bot.log gets everything, errors.log only the
problems (with the traceback), printed lines are filed too, and the real
bot.py starts with every part loaded and every /cs command built.

botlog.setup() takes over the console, so it runs in its own Python."""
import os, subprocess, sys, textwrap

BOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def in_fresh_python(tmp_path, code):
    env = dict(os.environ, DISCORD_TOKEN="x", STEAM_API_KEY="k", PYTHONPATH=BOT)
    env.pop("SERVER_PORT", None)
    done = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return done


def test_files_and_levels(tmp_path):
    done = in_fresh_python(tmp_path, """
        import botlog
        assert botlog.setup() is True
        print("an ordinary printed line")
        print("GUILD SYNC FAILED for 1: boom")
        botlog.decision("tickets", "opened ticket 0001")
        try:
            1 / 0
        except ZeroDivisionError as error:
            botlog.problem("sums went wrong", error)
        class NotFound(Exception): pass
        botlog.swallowed("somewhere", NotFound("gone"))
        botlog.swallowed("somewhere else", ValueError("bad"))
        import logging; logging.getLogger("discord.client").error("a discord.py error")
        botlog.flush()
    """)
    everything = (tmp_path / "logs" / "bot.log").read_text()
    errors = (tmp_path / "logs" / "errors.log").read_text()
    for wanted in ("an ordinary printed line", "GUILD SYNC FAILED", "[decision] tickets: opened ticket 0001",
                   "sums went wrong", "ZeroDivisionError", "Traceback", "somewhere", "a discord.py error"):
        assert wanted in everything, wanted
    assert "an ordinary printed line" not in errors and "opened ticket 0001" not in errors
    assert "NotFound" not in errors and "ValueError('bad')" in errors
    for wanted in ("GUILD SYNC FAILED", "sums went wrong", "Traceback", "ZeroDivisionError", "a discord.py error"):
        assert wanted in errors, wanted
    # printed lines still reach the console, once
    assert done.stdout.count("an ordinary printed line") == 1


def test_real_bot_loads_every_part_and_builds_commands(tmp_path):
    done = in_fresh_python(tmp_path, """
        import asyncio
        import bot as B
        import webapp

        async def no_server(): pass
        webapp.start = no_server

        async def main():
            await B.setup_hook()
            names = {c.qualified_name for c in B.cs.walk_commands()}
            for wanted in ("cs creator setup", "cs creator list", "cs botlogs", "cs automod unmute",
                           "cs automod mutes", "cs automod spam", "cs close", "cs ticket add",
                           "cs setroles setup", "cs live setup", "cs live status", "cs league sync",
                           "cs automod honeypot", "cs automod honeypotstatus",
                               "cs crossban check", "cs crossban lookup", "cs crossban add",
                               "cs crossban status", "cs crossban settings", "cs live feedback",
                               # 14 Nov 2026: unlocking launcher accounts, repeating giveaways
                               "cs mod resettoken", "cs mod unmute", "cs giveaway stoprepeat"):
                assert wanted in names, (wanted, sorted(names))
            # Discord refuses a command list it cannot read: build it as a sync would
            payload = B.cs.to_dict(B.bot.tree)
            assert payload["name"] == "cs"
            spam = next(c for c in B.cs.walk_commands() if c.qualified_name == "cs automod spam")
            assert "mute_minutes" in [p.name for p in spam.parameters]
            # the persistent buttons are registered, so they work after a restart
            ids = {item.custom_id for view in B.bot.persistent_views for item in view.children}
            for wanted in ("cscreator:yes", "cscreator:no", "cscreator:code_yes", "cscreator:code_no",
                           "close_ticket_button", "csverify:start", "cssetroles:updates", "cssetroles:pugs",
                           "cssetroles:region", "csleague:hours", "csfeedback:review", "csfeedback:feedback",
                           "csfeedback:togglereview", "identity_reset_button", "identity_refuse_button",
                           "giveaway_enter_button",
                           # 21 Nov 2026: the ticket form buttons and the star rating buttons
                           "csticket:open:launcher", "csticket:open:game", "csticket:open:other",
                           "csticket:rate:1", "csticket:rate:5"):
                assert wanted in ids, (wanted, ids)
            for cog in list(B.bot.cogs.values()):
                await B.bot.remove_cog(cog.qualified_name)
        asyncio.run(main())
        B.botlog.flush()
    """)
    everything = (tmp_path / "logs" / "bot.log").read_text()
    assert "Loaded 32 parts" in everything and "creators" in everything and "honeypot" in everything
    assert "translate" in everything
    assert "crossban" in everything and "feedback" in everything


def test_describe_interaction():
    import types
    sys.path.insert(0, BOT)
    import botlog
    user = types.SimpleNamespace(id=7, __str__=lambda self: "kiwi")
    base = dict(user=user, channel=types.SimpleNamespace(name="general"), guild=types.SimpleNamespace(name="CS"))
    command = types.SimpleNamespace(type=types.SimpleNamespace(name="application_command"), data={
        "name": "cs", "options": [{"type": 2, "name": "verify", "options": [
            {"type": 1, "name": "approve", "options": [{"type": 6, "name": "member", "value": "123"}]}]}]}, **base)
    line = botlog.describe_interaction(command)
    assert line.startswith("COMMAND /cs verify approve member=123 by ") and "#general of CS" in line
    button = types.SimpleNamespace(type=types.SimpleNamespace(name="component"),
                                   data={"custom_id": "cscreator:yes", "component_type": 2}, **base)
    assert botlog.describe_interaction(button).startswith("BUTTON cscreator:yes by ")
    form = types.SimpleNamespace(type=types.SimpleNamespace(name="modal_submit"), data={
        "custom_id": "cscreator:form", "components": [
            {"type": 1, "components": [{"type": 4, "custom_id": "link", "value": "twitch.tv/x"}]}]}, **base)
    assert "FORM cscreator:form [link=twitch.tv/x]" in botlog.describe_interaction(form)
    ping = types.SimpleNamespace(type=types.SimpleNamespace(name="autocomplete"), data={}, **base)
    assert botlog.describe_interaction(ping) is None


def test_cs_fits_in_discords_size_limit(tmp_path):
    """17 Oct 2026: Discord refuses the whole /cs command when its names,
    descriptions and choices add up to more than 8,000 characters, and then
    keeps showing the OLD command list, so new commands never appear. That is
    what happened when CrossBan was added (the log said "Command exceeds
    maximum size (8000)"). Kept under 7,500 so there is room for the next
    command; if this fails, shorten some descriptions."""
    done = in_fresh_python(tmp_path, """
        import asyncio
        import bot as B
        def size(d):
            n = len(d.get("name", "")) + len(d.get("description", ""))
            for c in d.get("choices") or []:
                n += len(c["name"]) + len(str(c["value"]))
            return n + sum(size(o) for o in d.get("options") or [])
        async def main():
            for module in B.COG_MODULES:
                await module.setup_cog(B.bot)
            d = B.cs.to_dict(B.bot.tree)
            print("CS_SIZE", size(d), len(d["options"]))
            for cog in list(B.bot.cogs.values()):
                await B.bot.remove_cog(cog.qualified_name)
        asyncio.run(main())
    """)
    line = next(l for l in done.stdout.splitlines() if l.startswith("CS_SIZE"))
    _, chars, count = line.split()
    assert int(chars) <= 7500, f"/cs is {chars} characters; Discord allows 8000"
    assert int(count) <= 25, f"/cs has {count} commands directly under it; Discord allows 25"
