# Made-up settings for every test, and keeps data.json away.

import os
import tempfile

os.environ.setdefault("STEAM_API_KEY", "test-key")
os.environ.setdefault("VERIFY_API_TOKEN", "secret")
# Our own Steam account (the rank helper), so tests never look it up online.
os.environ.setdefault("RANK_HELPER_STEAM_ID", "76561198000009004")
# storage.py writes data.json into the working folder: keep the test copy out
# of the bot folder so it can never replace the real one.
os.chdir(tempfile.gettempdir())
