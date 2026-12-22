"""App sources: the interface behind "where do apps come from".

Everything that lists, loads or deploys an app (Hub, workbench, deploy, vibe) asks an **app source**. The platform has two
built-in sources (plugins/gitsource.py: the platform's `examples/`, and the workspace, where every app is its own git repository) and a
plugin may add more (the `app_source` extension point of plugins/extensions.py, declared in plugin.toml; see docs/guides/write-a-plugin.md). A source gives:

    list_apps()                      the apps it has: [{id, summary, tags, version}], and `name`, `mark`, `i18n` when the app has them (hub/apptext.py `declared` reads them from a parsed app.toml);
                                     an app of a plugin's source shows its icon once it is installed, until then its character;
                                     version = the latest one, or None when there is none
    locate(name)                     the AppLoc of one app, or None
    resolve(loc, version=None)       the full id of a version (no version = the latest); raises SourceError
    versions(loc, limit)             the versions, newest first: [{version, short, at, subject}]
    extract(loc, version, dest)      put the files of that version into the folder `dest`; raises SourceError
    describe()                       {kind, label, tag}: its name for people and "example" / "mine" / "other"

and, optional, `subject`, `commit_time`, `dirty` (the working copy has changes that would not go live) and `content_ids` (versions with the
same live content have the same id) and `app_dirs()` (folders with a working copy that the workbench can run). A version is whatever the
source calls one (a git commit for the built-in sources) and never changes: the Hub caches what it took out. Its id is text of letters, digits,
`.`, `_` and `-` (it becomes a folder name); the first 8 characters are what people see.
"""
import re
from pathlib import Path

from i18n import Worded

# What a plugin that provides an app source imports: nothing from hub/ or the rest of the platform. These names are the public surface
# of this extension point and are kept together so that they can move to the public API module as one piece.
__all__ = ["AppSource", "AppLoc", "SourceError", "TAG_EXAMPLE", "TAG_MINE", "TAG_OTHER", "TAGS"]

EXAMPLE, WORKSPACE = "example", "workspace"            # kinds of the built-in sources
TAG_EXAMPLE, TAG_MINE, TAG_OTHER = "example", "mine", "other"
TAGS = (TAG_EXAMPLE, TAG_MINE, TAG_OTHER)
APP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


class SourceError(Worded):
    """A source cannot do what was asked (no such app or version, files unreadable...). The text is for people, in the language of the request."""


def check_app_name(name):
    if not isinstance(name, str) or not APP_NAME_RE.match(name):
        from hub import msg
        raise SourceError(msg.M("src.bad_name", name=repr(name)))
    return name


class AppLoc:
    """One app of a source. `dir` is its working folder (None when the source has none), `repo` the git repository that versions it and
    `path` where the app lies inside it ("" when the app is the repository, "examples/<name>" for an example); both only mean something to
    a git source. `source` is the AppSource that has it."""

    def __init__(self, source, app, directory=None, repo=None, path=""):
        self.source, self.app, self.path = source, app, path
        self.dir = Path(directory) if directory is not None else None
        self.repo = Path(repo) if repo is not None else None

    @property
    def kind(self):
        return self.source.kind

    @property
    def label(self):
        return self.source.label

    def describe(self):
        return self.source.describe()

    def __repr__(self):
        return "AppLoc(%s, %s)" % (self.kind, self.app)


class AppSource:
    """The interface (see the module doc). A plugin's source subclasses this and overrides what it has; `kind`, `label`, `tag` and `origin`
    of a plugin's source are filled in by the platform from plugin.toml."""

    kind = ""
    label = ""
    tag = TAG_OTHER
    origin = "builtin"                      # "builtin" or "plugin:<id>"
    dir = None                              # the folder with the apps' working copies, when there is one

    def describe(self):
        return {"kind": self.kind, "label": self.label, "tag": self.tag}

    # ---- what a source must have
    def list_apps(self):
        raise NotImplementedError

    def locate(self, name):
        raise NotImplementedError

    def resolve(self, loc, version=None):
        raise NotImplementedError

    def versions(self, loc, limit=20):
        raise NotImplementedError

    def extract(self, loc, version, dest):
        raise NotImplementedError

    # ---- optional, with defaults that are right for a source without a working copy
    def app_dirs(self):
        return []

    def missing(self, name):
        """The AppLoc to ask about an app this source does not have (resolve() then says why: no such app)."""
        return AppLoc(self, name)

    def subject(self, loc, version):
        return next((r["subject"] for r in self.versions(loc, 200) if r["version"] == version), "")

    def commit_time(self, loc, version):
        return next((r["at"] for r in self.versions(loc, 200) if r["version"] == version), None)

    def dirty(self, loc):
        return False

    def content_ids(self, loc, versions):
        return {v: v for v in dict.fromkeys(versions)}
