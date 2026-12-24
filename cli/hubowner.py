"""Who may write a connection file. (Which one a program reads is another question: cli/hubfile.py.)

`<state>/hub.json` belongs to the Live Hub of that state folder. Not only while it stands there: also while that Hub is starting and has written nothing yet, and after it was stopped and took its
file away. The folder says so itself: a Live Hub takes `<state>/hub.lock` before anything else, and that file stays (hub/deploystate.py). So nobody has to guess from what stands in hub.json at the moment.

  - The Live Hub writes its file (`publish`), whatever stands there, and looks every CHECK_SECONDS whether it is still its own (`keep`): when it is gone or names somebody else, it is written again and
    the journal says so. Two Live Hubs cannot fight over it, there is one per folder.
  - Any other Hub asks for the place (`claim`): the Hub that a workbench starts for itself writes beside the file (`hub.json.ui`), a Hub in the foreground is told that the place is taken.
  - Who ends takes away only what it wrote (`withdraw`).

To look and to write is one step: whoever does it holds the folder meanwhile. So a Hub that saw an empty folder cannot write after the Live Hub that came in between.
"""
import asyncio
import contextlib
import fcntl
import os
from pathlib import Path

from cli import hubfile
from cli.lang import T
from hub.deploystate import is_hub_file

BESIDE = ".ui"
CHECK_SECONDS = 2.0


class Taken(ValueError):
    pass


@contextlib.contextmanager
def _held(folder):
    """One program at a time, for the moment of a look and a write. The lock is on the folder itself, so it leaves nothing behind."""
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with contextlib.suppress(OSError):          # a file system that cannot lock a folder: look and write are two steps there
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _taken(path, own_state):
    if own_state is not None and os.path.realpath(own_state) == os.path.realpath(path.parent):
        return False                                # the Hub that asks holds the lock of this folder itself
    return is_hub_file(path) or hubfile.is_production(hubfile.read_raw(path))


def check(path):
    """Raises Taken when this place belongs to a Live Hub."""
    if _taken(Path(path), None):
        raise Taken(T("cli.hubfile.taken", path=path))


def claim(info, path, own_state=None, beside=False):
    """For every Hub that is not a Live Hub. Returns the file it wrote: `path`, or (beside) the one next to it when `path` belongs to a Live Hub; without `beside` that raises Taken.
    own_state: the state folder of the Hub that asks, when it has one."""
    path = Path(path)
    with _held(path.parent):
        if _taken(path, own_state):
            if not beside:
                check(path)
            path = path.with_name(path.name + BESIDE)
        hubfile.write(info, path)
    return path


def publish(info, path):
    """For the Live Hub, which holds the lock of its state folder."""
    with _held(Path(path).parent):
        hubfile.write(info, path)


def withdraw(info, path):
    with _held(Path(path).parent):
        hubfile.remove_if(path, info["pid"], info["port"])


def _put_right(info, path):
    """Returns None when the file is the Live Hub's, else what is to be said."""
    found = hubfile.read_raw(path)
    if isinstance(found, dict) and all(found.get(k) == info[k] for k in ("pid", "port", "token")):
        return None
    try:
        publish(info, path)
    except OSError as e:
        return T("cli.deploy.hubfile_lost", path=path, err=e)
    return T("cli.deploy.hubfile_back", path=path, pid=found["pid"]) if isinstance(found, dict) and found.get("pid") else T("cli.deploy.hubfile_gone", path=path)


async def keep(info, path, storage, say):
    """Until it is cancelled. The looks take their turn among the writes of the Hub, so one that is under way at the end of the Hub is over before `withdraw`."""
    last = None
    while True:
        await asyncio.sleep(CHECK_SECONDS)
        told = await storage.run(_put_right, info, path)
        if told and told != last:
            say(told)
        last = told
