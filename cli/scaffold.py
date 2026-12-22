"""weave app new: make <name>/ from a template in the workspace (edgeweave.toml's `workspace`; see weave config) and turn it into a git repository of its own
(template, a .gitignore containing .vibe/, a first commit; the commit uses the user's own git settings).
An existing folder is never overwritten; --dry-run only lists the files that would be made. A user's app is never written into the platform repository."""
import re
import shutil
import subprocess
from pathlib import Path

import plugins
from cli.lang import T

ROOT = Path(__file__).resolve().parent.parent
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")
RESERVED = {"bin", "out"}        # these two names in the workspace belong to vibe mode (links to the platform tools, verification output)
GITIGNORE = ".vibe/\n"            # the workbench's conversation and version records (vibe mode) are not versioned

APP_TOML = '''id = "{name}"
# name = "Room temperature"   # the title people see (without it: the id above); [i18n.<language>] name and summary: the same in another language
summary = ""              # one plain sentence: what this app does (the app list shows it)
tags = ["display"]
# interval_minutes = 15   # for an app that updates on a timer: how often (main.lua reads weave.settings.interval_minutes)
# [settings]              # the app's own settings, main.lua reads weave.settings.<name>

[needs.screen]            # all screens (with no screen the app fails to start)
kind  = "display.scene"
count = "all"

# add a section for any other capability, a thermometer for example:
# [needs.temp]
# kind  = "sense.temperature"
# count = "one"           # "one" = one of them; "all" = every one
# optional = true         # optional: when there is none the value is nil
'''

MAIN_LUA = '''-- {name}: the smallest app that runs. Write against capabilities only: no board names and no width or height numbers, read the size from .spec.
local weave = require "weave"
local screens = weave.need("screen")

for _, s in ipairs(screens) do
  local res = s:show(weave.layout.big_number(s.spec, { title = "{name}", value = 0, unit = "" }))
  if not res.ok then
    weave.log("screen " .. s.node .. " refused the scene:", res.error)
  end
end
'''


def plan(name, base=None):
    base = Path(base) if base else plugins.workspace_dir()
    d = base / name
    return d, {"app.toml": APP_TOML.replace("{name}", name), "main.lua": MAIN_LUA.replace("{name}", name), ".gitignore": GITIGNORE}


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd)] + list(args), capture_output=True, text=True)


def _check_identity(base):
    """The commit is made with the user's own git settings (user.name, user.email); the platform has none of its own.
    Say so before anything is created when git has no identity to use."""
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        r = _git(base, "var", var)
        if r.returncode != 0:
            why = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else var
            raise ValueError(T("cli.scaffold.no_identity", why=why))


def create(name, dry_run=False, base=None):
    """Make <workspace>/<name>/ and turn it into a git repository (template + .gitignore + a first commit). Returns (folder, file list).
    A name that is not valid, or exists already, raises ValueError."""
    if not NAME_RE.match(name) or name in RESERVED:
        raise ValueError(T("cli.scaffold.bad_name", reserved=T("cli.list_sep").join(sorted(RESERVED)), name=name))
    try:
        d, files = plan(name, base)
    except plugins.PluginError as e:
        raise ValueError(str(e)) from None
    if d.exists():
        raise ValueError(T("cli.scaffold.exists", path=d))
    if not dry_run:
        root = Path(base) if base else plugins.workspace_dir()          # first use: make the workspace folder
        root.mkdir(parents=True, exist_ok=True)
        _check_identity(root)
        d.mkdir(parents=True)
        try:
            for fn, text in files.items():
                (d / fn).write_text(text, encoding="utf-8")
            for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", T("cli.scaffold.commit_msg", name=name)]):
                r = _git(d, *cmd)
                if r.returncode != 0:
                    raise ValueError(T("cli.scaffold.git_failed", cmd=cmd[0], err=r.stderr.strip()[:300]))
        except (ValueError, OSError):
            shutil.rmtree(d, ignore_errors=True)               # 不留下做到一半的 app
            raise
    return d, sorted(files)
