"""25 Dec 2026: is every bot upload folder complete?

A bot file that uses another file of ours, which is neither in the upload nor on the bot host, stops the bot from
starting. It nearly could: NEXT's supporter_roles.py needs gift_messages.py, which was in no upload folder.

For every "BOT UPLOAD ..." folder: each file of ours that its files use must be in that folder, or already be on the
bot host by then. What is there by then comes from the folder's own "Fingerprints of the live bot files.txt", or,
without one, from the upload folders before it. Only file names are compared, not what is in them.

The folders are looked for beside the bot folder. When the bot was copied somewhere else for its tests, set
BOT_UPLOADS to the folder that holds them, or that test is skipped."""
import ast
import os
import re

import pytest

BOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOADS = os.environ.get("BOT_UPLOADS") or os.path.dirname(BOT)
LIST = "Fingerprints of the live bot files.txt"
# Never in the lists: one may hold a key, the other is only run by hand.
NOT_LISTED = {"reset_commands.py"}


def main_names(folder):
    return {f[:-3] for f in os.listdir(folder) if f.endswith(".py")}


OWN_MAIN = main_names(BOT)


def needs(source, in_cogs, own_main):
    """The files of ours this code uses, as "cogs/x.py" or "x.py". Also looks inside functions."""
    out = set()

    def cog(name):
        out.add(f"cogs/{name.split('.')[0]}.py")

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("cogs."):
                    cog(a.name[5:])
                elif a.name in own_main:
                    out.add(a.name + ".py")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "cogs" or (node.level == 1 and in_cogs and not module):
                for a in node.names:
                    cog(a.name)
            elif node.level == 0 and module.startswith("cogs."):
                cog(module[5:])
            elif node.level == 1 and in_cogs:
                cog(module)
            elif node.level == 0 and module in own_main:
                out.add(module + ".py")
    return out


def upload_files(folder):
    """What goes up from an upload folder: {"cogs/x.py": its place on this PC}."""
    out = {}
    for sub in sorted(os.listdir(folder)):
        path = os.path.join(folder, sub)
        if not os.path.isdir(path):
            continue
        if re.search(r"put (this|these) in the cogs folder", sub):
            start = "cogs/"
        elif re.search(r"put (this|these) in the main folder", sub):
            start = ""
        else:
            continue
        for f in os.listdir(path):
            if f.endswith(".py"):
                out[start + f] = os.path.join(path, f)
    return out


def listed(folder):
    path = os.path.join(folder, LIST)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8-sig") as f:
        names = [line.split(None, 1)[1].strip().replace("\\", "/") for line in f if len(line.split(None, 1)) == 2]
    return set(names) | NOT_LISTED


def missing(files, on_host, own_main=OWN_MAIN):
    """Lines such as "cogs/a.py needs cogs/b.py". Empty means complete."""
    there = set(files) | set(on_host)
    own = set(own_main) | {f[:-3] for f in files if "/" not in f}
    out = []
    for name, path in sorted(files.items()):
        with open(path, encoding="utf-8-sig") as f:
            used = needs(f.read(), name.startswith("cogs/"), own)
        out += [f"{name} needs {n}" for n in sorted(used - there)]
    return out


def test_the_bot_folder_itself_is_complete():
    files = {f: os.path.join(BOT, f) for f in os.listdir(BOT) if f.endswith(".py")}
    cogs = os.path.join(BOT, "cogs")
    files.update({"cogs/" + f: os.path.join(cogs, f) for f in os.listdir(cogs) if f.endswith(".py")})
    assert missing(files, set()) == []


def test_every_upload_folder_is_complete():
    folders = sorted(d for d in os.listdir(UPLOADS)
                     if d.startswith("BOT UPLOAD") and os.path.isdir(os.path.join(UPLOADS, d)))
    if not folders and not os.environ.get("BOT_UPLOADS"):
        pytest.skip("no BOT UPLOAD folders beside this copy of the bot: set BOT_UPLOADS")
    assert folders, f"no BOT UPLOAD folders in {UPLOADS}"
    on_host = None
    for name in folders:
        folder = os.path.join(UPLOADS, name)
        files = upload_files(folder)
        assert files, f"{name}: no bot files found in it"
        own_list = listed(folder)
        on_host = own_list if own_list is not None else on_host
        assert on_host is not None, f"{name}: no list of the files that are live by then"
        assert missing(files, on_host) == [], name
        on_host = on_host | set(files)


def test_a_forgotten_file_is_found(tmp_path):
    cogs = tmp_path / "2 - put these in the cogs folder"
    cogs.mkdir()
    (cogs / "supporter_roles.py").write_text(
        "import json\nimport storage\nfrom cogs import gift_messages\n\n"
        "def later():\n    from cogs.feedback import find_staff_channel\n", encoding="utf-8")
    kept = tmp_path / "the same files before the change"
    kept.mkdir()
    (kept / "gift_messages.py").write_text("", encoding="utf-8")  # a kept copy does not go up

    files = upload_files(str(tmp_path))
    assert set(files) == {"cogs/supporter_roles.py"}
    assert missing(files, {"storage.py", "cogs/feedback.py"}) == ["cogs/supporter_roles.py needs cogs/gift_messages.py"]
    assert missing(files, {"cogs/feedback.py", "cogs/gift_messages.py"}) == ["cogs/supporter_roles.py needs storage.py"]

    (cogs / "gift_messages.py").write_text("", encoding="utf-8")
    assert missing(upload_files(str(tmp_path)), {"storage.py", "cogs/feedback.py"}) == []
