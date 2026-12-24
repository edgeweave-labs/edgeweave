"""What the service manager (systemd) hears from a program that is asked to end, and the end itself.

At a stop systemd sends SIGTERM, waits for a fixed time (`TimeoutStopSec`) and kills. How long a disk takes to confirm a file has no upper limit, so no number in a unit is right: a short one
cuts off a Hub that is still writing, a long one waits as long for a Hub that hangs. So the program says it itself: as long as something waits for the disk it asks for more time, again and again
(`EXTEND_TIMEOUT_USEC`, sd_notify(3)). When nothing waits it is silent. So `TimeoutStopSec` of the unit is how long there may be no word of progress, and a Hub that hangs for another reason is ended after it.

The unit needs `NotifyAccess=main` (docs/reference/weave-hub.service.example). Without a service manager (a terminal, the tests) nothing is said.
"""
import atexit
import contextlib
import os
import socket
import sys
import threading

EVERY = 0.5         # seconds between two looks at what waits; the first message must come before the limit of the unit is over
MORE = 120.0        # how long the program may be silent afterwards, the same as TimeoutStopSec of the unit: a disk that stands still can also hold up a program that has to be read back into memory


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
def still_writing(unwritten, every=EVERY, more=MORE):
    """While the body runs, the service manager hears about everything that still has to be written. unwritten(): words for it, or None when nothing waits.
    It has a thread of its own: what it says is true also when the event loop is held up by something else."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        yield
        return
    over = threading.Event()

    def run():
        while not over.is_set():
            what = unwritten()
            if what is not None:
                _tell(address, "EXTEND_TIMEOUT_USEC=%d\nSTATUS=Stopping: %s" % (more * 1e6, what))
            over.wait(every)
    threading.Thread(target=run, name="edgeweave-still-writing", daemon=True).start()
    try:
        yield
    finally:
        over.set()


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
