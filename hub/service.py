"""What the service manager (systemd) hears from a program that is asked to end, and the end itself.

At a stop systemd sends SIGTERM, waits for a fixed time (`TimeoutStopSec`) and kills. How long a disk takes to confirm a file has no upper limit, so no number in a unit is right: a short one
cuts off a Hub that is still writing, a long one waits as long for a Hub that hangs. So the program says it itself: as long as something waits for the disk it asks for more time, again and again
(`EXTEND_TIMEOUT_USEC`, sd_notify(3)). When nothing waits it is silent. So `TimeoutStopSec` of the unit is how long there may be no word of progress, and a Hub that hangs for another reason is ended after it.

The unit needs `NotifyAccess=main` (docs/reference/weave-hub.service.example). Without a service manager nothing is told to systemd; on a terminal one line is printed instead (and in the tests, nowhere).
"""
import atexit
import contextlib
import os
import socket
import sys
import threading

from hub import msg

EVERY = 0.5         # seconds between two looks at what waits; the first message must come before the limit of the unit is over
MORE = 120.0        # how long the program may be silent afterwards, the same as TimeoutStopSec of the unit: a disk that stands still can also hold up a program that has to be read back into memory
TERMINAL_GRACE = 2.0  # a stop faster than this says nothing on the terminal either


def _tell(address, text):
    """One message. A manager that does not listen is no reason to stop writing."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.settimeout(1.0)
            s.connect("\0" + address[1:] if address[0] == "@" else address)
            s.sendall(text.encode("utf-8"))
    except OSError:
        pass


def nobody_listens():
    """systemd started this very process and does not listen to it: a unit without `NotifyAccess=main`, which cuts off a stop that takes longer than its limit."""
    return os.environ.get("SYSTEMD_EXEC_PID") == str(os.getpid()) and not os.environ.get("NOTIFY_SOCKET")


def in_words(waiting):
    """`waiting`: what Storage.waiting() of each Storage says. Words for all of it, or None when nothing waits."""
    waiting = [w for w in waiting if w]
    if not waiting:
        return None
    _, what, seconds = max(waiting, key=lambda w: w[2])
    return "%d to write, %s for %d s" % (sum(n for n, _, _ in waiting), os.path.basename(what), seconds)


@contextlib.contextmanager
def still_writing(unwritten, every=EVERY, more=MORE, terminal_grace=TERMINAL_GRACE):
    """While the body runs, whoever asked it to end hears about everything that still has to be written: the service
    manager (EXTEND_TIMEOUT_USEC, sd_notify(3)), and a terminal (one line, only when something actually waits past a
    short grace, so a Ctrl-C during a slow write is answered instead of silence). unwritten(): words for it, or None
    when nothing waits. When nothing waits it is silent everywhere.
    The telling has threads of its own: what they say is true also when the event loop is held up by something else."""
    address = os.environ.get("NOTIFY_SOCKET")
    over = threading.Event()
    if address:
        threading.Thread(target=lambda: _notify(address, unwritten, over, every, more),
                         name="edgeweave-still-writing", daemon=True).start()
    if sys.stderr.isatty():
        lang = msg.current()          # a thread starts in the default language: carry this one's over
        threading.Thread(target=lambda: _terminal_note(unwritten, over, terminal_grace, lang),
                         name="edgeweave-stopping-note", daemon=True).start()
    try:
        yield
    finally:
        over.set()


def _notify(address, unwritten, over, every, more):
    while not over.is_set():
        what = unwritten()
        if what is not None:
            _tell(address, "EXTEND_TIMEOUT_USEC=%d\nSTATUS=Stopping: %s" % (more * 1e6, what))
        over.wait(every)


def _terminal_note(unwritten, over, grace, lang=None):
    """One line on the terminal when the stop is still waiting for the disk past the grace."""
    if over.wait(grace):
        return
    what = unwritten()
    if what is not None:
        with msg.using(lang or msg.current()):
            print(msg.M("service.stopping_note", waiting=what), flush=True)


def leave(code):
    """End the process now. For a program that has stored everything: Python itself would first wait for every thread, without a limit, and what a thread still does (git, an address that does not
    answer, a build) is for nobody any more."""
    atexit._run_exitfuncs()              # what registered itself for the end (temporary folders, logging) still has its turn
    for f in (sys.stdout, sys.stderr):
        try:
            f.flush()
        except (OSError, ValueError):
            pass
    os._exit(code)
