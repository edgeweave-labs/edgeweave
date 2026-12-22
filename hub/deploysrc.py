"""What the Hub asks of an app source (plugins/appsource.py): each function validates the app's name and then asks the source that has the app
(`loc.source`: the platform's examples and workspace, which are git, or an app source of a plugin).

`loc` is a plugins.appsource.AppLoc (.source = the source, .app = the name). A version is whatever the source calls one (a git commit for the
built-in sources); it never changes, so the files taken out of it (the state folder, hub/deploystate.py) are cached by version.
"""
import re

from hub import msg
from plugins.appsource import SourceError, check_app_name   # noqa: F401  (the Hub's code and tests take them from here)

VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")     # a version id becomes a folder name in the state folder: nothing else is accepted from a source


def _version_ok(version):
    if not isinstance(version, str) or not VERSION_RE.match(version):
        raise SourceError(msg.M("src.bad_version", version=repr(version)))
    return version


def resolve(loc, version=None):
    """The full id of the version. No version = the latest one of this app."""
    check_app_name(loc.app)
    return _version_ok(loc.source.resolve(loc, version))


def subject(loc, version):
    return loc.source.subject(loc, version)


def commit_time(loc, version):
    return loc.source.commit_time(loc, version)


def log(loc, limit=20):
    """The latest versions of the app, newest first: [{version, short, at, subject}]."""
    check_app_name(loc.app)
    return loc.source.versions(loc, limit)


def dirty(loc):
    """True when the app's working copy has changes that are not in a version (they do not go live)."""
    check_app_name(loc.app)
    return loc.source.dirty(loc)


def content_ids(loc, versions):
    """{version: id of what goes live}: two versions with the same id install the same files."""
    check_app_name(loc.app)
    return loc.source.content_ids(loc, versions)


def list_apps(source):
    """Every app of a source (also those not installed yet): [{id, summary, tags, version}]."""
    return source.list_apps()


def extract(loc, version, dest):
    """Put the files of `version` into the folder `dest` (left alone when it is already there) and return it."""
    check_app_name(loc.app)
    return loc.source.extract(loc, _version_ok(version), dest)
