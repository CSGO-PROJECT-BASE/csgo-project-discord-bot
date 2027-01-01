"""
What each kind of ticket asks: the TOPICS table behind the panel's buttons,
with each form's questions and the files the player is told to send. NOT a
cog. The keys (launcher, game...) are part of saved button ids, so they must
never change. Split out of cogs/tickets.py on 19 Dec 2026.
"""

MIN_SUMMARY_LETTERS = 20

MIN_SUMMARY_WORDS = 3

INSTALL_FOLDER = (
    "**Where is my CS:GO Project folder?**\n"
    "`C:\\Program Files (x86)\\CSGO Project`, unless you picked somewhere else when you installed. "
    "If it isn't there, right-click your CS:GO Project desktop shortcut and pick **Open file location**."
)

_SUMMARY = {
    "id": "summary", "label": "Briefly, what's the problem?", "long": True, "required": True,
    "min": MIN_SUMMARY_LETTERS, "max": 1000,
}

_ERROR_MESSAGE = {
    "id": "error_message", "label": "Any error message? (word for word)", "required": False, "max": 300,
    "placeholder": "Leave empty if there wasn't one",
}

# One entry per button on the panel, in the order they are shown.
#   button     the words on the button (and the form's title)
#   prefix     the ticket channel is called <prefix>-0042
#   questions  the boxes on the form: at most five, labels at most 45 letters
#   evidence   what the bot asks for in the ticket once it is open
TOPICS = {
    "launcher": {
        "button": "Launcher problem", "emoji": "🚀", "prefix": "launcher",
        "questions": [
            dict(_SUMMARY, placeholder="For example: the launcher stays on a black screen after I sign in"),
            {"id": "when", "label": "When did it start? What were you doing?", "required": True, "min": 5, "max": 300,
             "placeholder": "For example: since last night's update, when I press Play"},
            _ERROR_MESSAGE,
        ],
        "evidence": (
            "**The launcher log**\n"
            "1. Open your CS:GO Project folder, then the `logs` folder inside it.\n"
            "2. Drag the newest file called `CSGO Project Launcher log (date and time).log` into this channel.\n\n"
            "A screenshot of what you see on screen helps as well.\n\n" + INSTALL_FOLDER
        ),
    },
    "game": {
        "button": "Game problem or crash", "emoji": "🎮", "prefix": "game",
        "questions": [
            dict(_SUMMARY, placeholder="For example: the game closes by itself a few minutes into a match"),
            {"id": "when", "label": "When does it happen?", "required": True, "min": 5, "max": 300,
             "placeholder": "For example: joining a match, on Mirage, about 10 minutes in"},
            _ERROR_MESSAGE,
        ],
        "evidence": (
            "**1. The game log, `gc_log.txt`**\n"
            "It's in your CS:GO Project folder, next to `CSGO Project.exe`. Drag it into this channel. "
            "If you've started the game again since the problem, send `gc_log.1.txt` too: that one is the log "
            "from the time before.\n\n"
            "**2. If the game crashed, the crash log**\n"
            "Open the `logs` folder in your CS:GO Project folder, then `game crashes`. Send the newest "
            "`GAME CRASH (date and time).txt`, and the `.dmp` file with the same name if Discord lets you upload it.\n\n"
            "**3. The launcher log** from the same `logs` folder: the newest "
            "`CSGO Project Launcher log (date and time).log`.\n\n"
            "A screenshot of any error message helps as well.\n\n" + INSTALL_FOLDER
        ),
    },
    "install": {
        "button": "Install or update problem", "emoji": "📦", "prefix": "install",
        "questions": [
            dict(_SUMMARY, placeholder="For example: the update stops at 60% and says a file failed its check"),
            {"id": "reference", "label": "Code from the installer, if it gave one", "required": False, "max": 40,
             "placeholder": "Looks like CS-7K4QX. Shown after you press Send to the team"},
            _ERROR_MESSAGE,
        ],
        "evidence": (
            "**The installer's report code**\n"
            "When the installer shows a problem, press **Send to the team** on that screen. It gives you a short "
            "code that looks like `CS-7K4QX`. Post that code here and staff can pull up the full report.\n\n"
            "If the installer never got that far, send a screenshot of the installer window instead, and say "
            "roughly how much free space is on the drive you're installing to."
        ),
    },
    "report": {
        "button": "Report a player", "emoji": "🚩", "prefix": "report",
        "questions": [
            dict(_SUMMARY, label="What did they do?",
                 placeholder="For example: locking on through smokes all match, or team killing on purpose"),
            {"id": "who", "label": "Who? (name or Steam profile link)", "required": True, "min": 2, "max": 200},
            {"id": "match", "label": "Which match? (date, time, map)", "required": True, "min": 3, "max": 200,
             "placeholder": "For example: today about 8pm UK time, Inferno"},
        ],
        "evidence": (
            "**Anything that shows it**\n"
            "- A clip or screenshots of what they did, or a link to one.\n"
            "- The round numbers or times in the match where it happened, so staff can go straight to them in "
            "the recording.\n"
            "- Their Steam profile link, if you only gave a name.\n\n"
            "Without something to look at, staff can only note the report."
        ),
    },
    "ban": {
        "button": "Ban or locked account", "emoji": "🔒", "prefix": "ban",
        "questions": [
            dict(_SUMMARY, label="What happened?",
                 placeholder="For example: I was banned after last night's match and I don't know why"),
            {"id": "steam", "label": "Your Steam profile link", "required": True, "min": 5, "max": 200,
             "placeholder": "https://steamcommunity.com/profiles/..."},
            {"id": "ban_message", "label": "What does the ban or lock message say?", "required": False, "max": 300,
             "placeholder": "Word for word if you can"},
        ],
        "evidence": (
            "**A screenshot of the message**\n"
            "Send a screenshot of the ban or lock message as it shows in the launcher or in the game, with the "
            "whole window in view.\n\n"
            "If it's about a match, say which one (date, time, map). If your account is locked after a new PC "
            "or a reinstall, the launcher's own **Open a ticket** button on the lock screen is quicker."
        ),
    },
    "payment": {
        "button": "Supporter or payment", "emoji": "💳", "prefix": "payment",
        "questions": [
            dict(_SUMMARY, placeholder="For example: I joined Supporter on Patreon an hour ago and have no perks yet"),
            {"id": "patreon", "label": "The name on your Patreon account", "required": False, "max": 100},
            {"id": "paid_when", "label": "When did you pay? (date and time)", "required": False, "max": 100},
        ],
        "evidence": (
            "**Proof of the membership**\n"
            "Send a screenshot of your membership on Patreon, or of the receipt email. Also say whether you've "
            "pressed **Link Patreon** on the Shop page of our website, and **Connect Discord** in the launcher.\n\n"
            "**Never post card numbers, bank details or passwords.** Cover them up if they're in the screenshot. "
            "Staff will never ask for them."
        ),
    },
    "other": {
        "button": "Something else", "emoji": "❓", "prefix": "ticket",
        "questions": [
            dict(_SUMMARY, placeholder="Say what you need help with in a sentence or two"),
            {"id": "details", "label": "Anything else staff should know?", "long": True, "required": False, "max": 500},
        ],
        "evidence": (
            "**Anything that shows it**\n"
            "Send screenshots, a clip or links that show what you mean. The more staff can see, the quicker "
            "they can help."
        ),
    },
}
