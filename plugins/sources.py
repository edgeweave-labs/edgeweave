"""Where boards and apps come from: the core, the user's workspace, and plugins. Everything that lists, loads or
deploys an app (Hub, workbench, simcheck, deploy, vibe) asks here instead of looking at one hard-coded folder."""
from pathlib import Path

import plugins

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = ROOT / "examples"

EXAMPLE, WORKSPACE, PLUGIN = "example", "workspace", "plugin"
LABELS = {EXAMPLE: "範例", WORKSPACE: "我的"}      # plugin apps are labelled "外掛 <id>"


class AppSource:
    """A folder with one sub-folder per app, plus the git repository that versions it (for deploy)."""

    def __init__(self, kind, apps_dir, repo, prefix, plugin_id=None):
        self.kind, self.dir, self.repo, self.prefix, self.plugin = kind, Path(apps_dir), Path(repo), prefix, plugin_id

    @property
    def label(self):
        return "外掛 %s" % self.plugin if self.kind == PLUGIN else LABELS[self.kind]

    def describe(self):
        return {"kind": self.kind, "label": self.label, "plugin": self.plugin}

    def app_dirs(self):
        if not self.dir.is_dir():
            return []
        return [d for d in sorted(self.dir.iterdir()) if d.is_dir() and (d / "app.toml").exists()]

    def __repr__(self):
        return "AppSource(%s, %s)" % (self.kind, self.dir)


def app_sources(include_missing=False):
    """Every app folder, in precedence order: workspace, plugins, examples. A folder listed twice (the workspace is
    often also a plugin's `apps/`) appears once, as the workspace. Folders that do not exist are left out."""
    out, seen = [], set()

    def add(src):
        key = src.dir.resolve()
        if key in seen or (not include_missing and not src.dir.is_dir()):
            return
        seen.add(key)
        out.append(src)

    ws = plugins.workspace_apps_dir()
    add(AppSource(WORKSPACE, ws, ws.parent, "apps"))
    for p in plugins.discover().loaded:
        add(AppSource(PLUGIN, p.apps_dir, p.root, "apps", p.id))
    add(AppSource(EXAMPLE, EXAMPLES_DIR, ROOT, "examples"))
    return out


def find_app(name):
    """(AppSource, app dir) of the first source that has an app called `name`, or (None, None)."""
    for s in app_sources():
        d = s.dir / name
        if (d / "app.toml").is_file():
            return s, d
    return None, None


def board_dirs():
    """Folders with board descriptions: the core's first, then each plugin's."""
    return [ROOT / "boards"] + [p.boards_dir for p in plugins.discover().loaded if p.boards_dir.is_dir()]
