"""Where boards and apps come from. Apps have two sources only: the platform's examples (examples/, versioned with the platform)
and the workspace (a plain folder; every app in it is its own git repository with app.toml at its root). Everything that lists,
loads or deploys an app (Hub, workbench, simcheck, deploy, vibe) asks here instead of looking at one hard-coded folder."""
from pathlib import Path

import plugins

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = ROOT / "examples"

EXAMPLE, WORKSPACE = "example", "workspace"
LABELS = {EXAMPLE: "範例", WORKSPACE: "我的"}


class AppLoc:
    """One app and the git repository that versions it: `repo` is the repository's top folder, `path` is where the app lies inside
    it ("" when the app is the repository, "examples/<name>" for an example)."""

    def __init__(self, kind, app, directory, repo, path):
        self.kind, self.app, self.dir, self.repo, self.path = kind, app, Path(directory), Path(repo), path

    @property
    def label(self):
        return LABELS[self.kind]

    def describe(self):
        return {"kind": self.kind, "label": self.label}

    def __repr__(self):
        return "AppLoc(%s, %s)" % (self.kind, self.dir)


class AppSource:
    """A folder with one sub-folder per app. With `repo` (the examples: they live in the platform's repository) the apps are
    folders inside that repository; without it (the workspace) every app folder is a git repository of its own."""

    def __init__(self, kind, apps_dir, repo=None):
        self.kind, self.dir, self.repo = kind, Path(apps_dir), Path(repo) if repo else None

    @property
    def label(self):
        return LABELS[self.kind]

    def describe(self):
        return {"kind": self.kind, "label": self.label}

    def app_dirs(self):
        if not self.dir.is_dir():
            return []
        return [d for d in sorted(self.dir.iterdir()) if d.is_dir() and not d.name.startswith(".") and (d / "app.toml").exists()]

    def locate(self, name):
        """The AppLoc of `name` when this source has it (an app.toml in its folder), else None."""
        d = self.dir / name
        if not (d / "app.toml").is_file():
            return None
        return self.loc_for(d)

    def loc_for(self, d):
        d = Path(d)
        if self.repo is None:
            return AppLoc(self.kind, d.name, d, d, "")
        return AppLoc(self.kind, d.name, d, self.repo, d.relative_to(self.repo).as_posix())

    def locs(self):
        return [self.loc_for(d) for d in self.app_dirs()]

    def __repr__(self):
        return "AppSource(%s, %s)" % (self.kind, self.dir)


def examples_source():
    return AppSource(EXAMPLE, EXAMPLES_DIR, ROOT)


def app_sources(include_missing=False):
    """Every app folder, in precedence order: workspace, examples (the first one with a name wins). Folders that do not exist
    are left out."""
    out = []
    for src in (AppSource(WORKSPACE, plugins.workspace_dir()), examples_source()):
        if include_missing or src.dir.is_dir():
            out.append(src)
    return out


def find_app(name):
    """(AppSource, app dir) of the first source that has an app called `name`, or (None, None)."""
    for s in app_sources():
        loc = s.locate(name)
        if loc:
            return s, loc.dir
    return None, None


def board_dirs():
    """Folders with board descriptions: the core's first, then each plugin's."""
    return [ROOT / "boards"] + [p.boards_dir for p in plugins.discover().loaded if p.boards_dir.is_dir()]
