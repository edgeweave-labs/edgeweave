"""What this process offers to whoever opens its pages. The one place that decides it; everything else asks here.

On your own computer (`weave ui`, `weave hub`, every command) nothing is held back, and this module changes nothing. A program that embeds the workbench for other
people calls `only(...)` once, before anything else:

    offers.only({"agent"}, folder)      of the KINDS below only "agent"; nothing at all: only((), folder)

From then on, in this process:
  - a route of the workbench answers only when workbench/routes.py says what kind it is and that kind is offered. A route that is not in that table does not
    answer either: a new one is held back until somebody has decided. To the outside it is an address that does not exist;
  - an AI agent, a firmware build or a flasher does not start unless its kind is offered, whatever asked for it (`need`);
  - `folder` takes the place of the folders and settings of the person who runs the process: no edgeweave.toml, plugins, apps, models or state folder of theirs is
    read or written, and neither are the environment variables that name them. The program's own settings may be in <folder>/edgeweave.toml;
  - a Hub that is already running is used only when it says that it runs without other plugins than this process (`check_hub`): what its devices show and what its
    log says would otherwise come from them.

The setting belongs to the process, like plugins.configure(), and there is no way to widen it from a request.
"""
import os
from pathlib import Path

PLAIN = "plain"                  # the workbench itself: always offered
KINDS = {
    "agent": "starts an AI agent on this computer",
    "machine": "builds firmware on this computer or writes to a device on its USB port",
    "lan": "calls an address inside this network that somebody types in",
}

_only = None                     # None: everything (your own computer), else the kinds that are offered
_folder = None


class NotOffered(RuntimeError):
    """This process does not do that for the people who use it."""


def only(kinds, folder):
    """Hold back everything but `kinds`, and use `folder` instead of the folders and settings of the person who runs this process."""
    global _only, _folder
    kinds = frozenset(kinds)
    if kinds - set(KINDS):
        raise ValueError("there is no such kind: %s (there are: %s)" % (", ".join(sorted(kinds - set(KINDS))), ", ".join(KINDS)))
    folder = Path(folder).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    _only, _folder = kinds, folder
    _forget()


def everything():
    """Back to the start: nothing is held back (tests)."""
    global _only, _folder
    _only = _folder = None
    _forget()


def _forget():
    import plugins
    plugins.reset()              # what was read from the other folders


def limited():
    return _only is not None


def folder():
    """The folder that stands in for the ones of the person who runs this process, or None."""
    return _folder


def own_path(env, default, name):
    """A file or folder of the person who runs this process: the environment variable `env`, else `default`. When the process serves other people: <folder>/<name>, whatever the environment says."""
    return _folder / name if _folder else Path(os.environ.get(env) or default).expanduser()


def offered(kind):
    """`kind`: one of KINDS or PLAIN. None (nobody has said what it is) is offered only when nothing is held back."""
    return _only is None or kind == PLAIN or kind in _only


def need(kind):
    if not offered(kind):
        raise NotOffered("not offered here: %s" % KINDS.get(kind, kind))


def told(d, *mine):
    """`d` for a page: the keys `mine` (where a file is on this computer, how its Hub is reached, which commit runs) are for the person who runs this process. When it serves other people they are
    left out."""
    return {k: v for k, v in d.items() if k not in mine} if limited() else d


def check_hub(info):
    """`info` is what a running Hub wrote about itself (hub.json)."""
    if _only is None:
        return
    import plugins
    theirs = info.get("plugins")
    if not isinstance(theirs, list):
        raise NotOffered("this Hub does not say which plugins it runs with (it is older than this workbench), so it is not used here")
    extra = sorted(set(map(str, theirs)) - set(plugins.loaded_ids()))
    if extra:
        raise NotOffered("this Hub runs with plugins of its own (%s); what they show belongs to the person who runs it, so it is not used here" % ", ".join(extra))
