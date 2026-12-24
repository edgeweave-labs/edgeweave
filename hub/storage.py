"""The one way the Hub writes files while it serves devices.

A disk may take seconds to answer (`fsync` on a busy machine took up to 29). The event loop never waits for it: a write is handed over, and one thread per
Storage carries the writes out in the order in which they were handed over. A caller that has promised "it is stored" awaits the ticket it got, and only that
caller waits.

    storage.put(path, data)              the whole file becomes `data`
    storage.remove(path)                 the file goes away
    storage.append(path, data)           for logs: at the end of the file, without fsync
    storage.run(fn, *args)               any other file work, in its turn: moving a folder, read-change-write of a file
    await any of them                    returns when it is on the disk, raises what went wrong
    storage.read_text(path)              the newest content that was handed over, else what the file has
    await storage.settled()              everything handed over so far has been carried out
    storage.waiting()                    what has not been carried out yet, for who is asked to end (hub/service.py)

What holds:
  - Order. What was handed over first is on the disk first, across all files of one Storage.
  - Newest version. When a file is handed over again before its turn has come, only the newest content is written, at the newer place in the order; who waits for the
    older one waits for the newer one. A file that changes all the time still reaches the disk: the thread takes everything that waits and finishes it before it takes more.
  - Whole files. A file is written beside the old one, synced, and renamed over it, then the folder is synced: after a crash the file is the old or the new version,
    never a part, and what was reported as stored is still there.
  - Nothing is lost quietly. Each failure goes to `on_error(what, exception)` on the event loop (the Hub: trace event `storage_error` and the log), and to whoever awaits it.
    `keep=True` is for a file that mirrors what the Hub has in memory: the failed content stays wanted and is tried again with the next write (reported once), unless a newer version replaces it.
  - Folders. `remove_folder` takes the name away first, so a folder that is there is complete; a log gets whole lines (`append_line`).
  - The end. A process that ends in an orderly way first finishes what was handed over (`settled()` in Hub.stop; the interpreter waits for the thread too).

Without a running event loop (the command line, a worker thread) every call does its work before it returns and raises when it fails.
"""
import asyncio
import concurrent.futures
import itertools
import logging
import os
import shutil
import threading
import time
from collections import OrderedDict
from pathlib import Path

from hub import private

log = logging.getLogger("edgeweave.storage")

GONE = object()                  # the newest "content" of a file that was removed


def sync_dir(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_file(path, data):
    """Replace a file as a whole: old version or new version, never a part. Waits for the disk: on an event loop use Storage.put. This is also for functions given to Storage.run."""
    path = Path(path)
    private.folder(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with private.open_file(tmp, "wb") as f:
            f.write(data.encode("utf-8") if isinstance(data, str) else data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    sync_dir(path.parent)


def append_line(path, line):
    """One more line of a log, without waiting for the disk. Returns how long the file is now. A piece of a line that a kill left at the end goes away first: it would take this line with it."""
    private.folder(Path(path).parent)
    with private.open_file(path, "ab") as f:
        if f.tell():
            with open(path, "rb") as old:
                old.seek(-1, os.SEEK_END)
                if old.read(1) != b"\n":
                    old.seek(0)
                    f.truncate(old.read().rfind(b"\n") + 1)
        f.write((line + "\n").encode("utf-8"))
        f.flush()
        return os.fstat(f.fileno()).st_size


GOING = ".gone-"                 # no app and no device has a name that begins with a dot


def remove_folder(path):
    """A folder goes away as a whole: first its name, then what is in it. So one that is there is complete, also after a kill (`sweep` takes the rest away). No folder is no error."""
    path = Path(path)
    for n in itertools.count():
        going = path.with_name("%s%s%s" % (GOING, path.name, "~%d" % n if n else ""))
        shutil.rmtree(going, ignore_errors=True)
        if not os.path.lexists(going):                  # an earlier one that cannot be taken away (a file of somebody else in it) does not keep this one
            break
    try:
        os.rename(path, going)
    except OSError:
        return   # no folder, or the parent folder cannot be written: no error (the public release's rmtree ignored errors the same way)
    shutil.rmtree(going, ignore_errors=True)


def sweep(folders):
    """What `remove_folder` had not finished in these folders when the program was killed."""
    for folder in folders:
        for p in Path(folder).glob(GOING + "*"):
            shutil.rmtree(p, ignore_errors=True)


def _append(path, data):
    with private.open_file(path, "ab") as f:
        f.write(data)


def _remove(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        return
    sync_dir(os.path.dirname(path) or ".")


class Ticket(concurrent.futures.Future):
    """What a write returns. Awaiting it waits until the write is on the disk; a waiter that is cancelled does not cancel the write."""

    def __await__(self):
        return asyncio.shield(asyncio.wrap_future(self)).__await__()


class _Op:
    __slots__ = ("what", "work", "path", "data", "keep", "on_error", "loop", "ticket")

    def __init__(self, what, work, path=None, data=None, keep=False, on_error=None):
        """path: the file whose newest content this is (put, remove); None for other work."""
        self.what, self.work, self.path, self.data, self.keep, self.on_error = what, work, path, data, keep, on_error
        self.loop, self.ticket = _loop(), Ticket()


def _loop():
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _nothing():
    pass


def log_error(what, error):
    log.error("could not store %s: %s: %s", what, type(error).__name__, error)


class Storage:
    def __init__(self, on_error=log_error):
        """on_error(what, exception): called on the event loop that handed the write over."""
        self.on_error = on_error
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="edgeweave-storage")      # the thread starts with the first write; a process that ends waits for it
        self._lock = threading.Lock()
        self._queue = OrderedDict()      # what waits for its turn, oldest first: path (put, remove) or a number (other work) -> _Op
        self._newest = {}                # path -> the _Op with its newest content, until that is on the disk
        self._unsaved = {}               # path -> the _Op of a content that could not be written and is still wanted (keep=True)
        self._n = 0
        self._busy = False
        self._worker = None              # the thread that is carrying out work now
        self._left, self._at = 0, None   # how many of what the thread took are not done yet; what it is at, since when

    # ---- handing over

    def put(self, path, data, keep=False, on_error=None):
        """The whole file becomes `data` (text or bytes). on_error(what, exception): instead of the Storage's own, for a failure that has an owner."""
        path = os.fspath(path)
        return self._hand_over(_Op(path, lambda: write_file(path, data), path, data, keep, on_error))

    def remove(self, path):
        path = os.fspath(path)
        return self._hand_over(_Op(path, lambda: _remove(path), path, GONE))

    def append(self, path, data):
        path, data = os.fspath(path), data.encode("utf-8") if isinstance(data, str) else data
        pieces = [data]
        op = _Op(path, lambda: _append(path, b"".join(pieces)), data=pieces)
        if op.loop is not None:
            with self._lock:
                last = self._queue[next(reversed(self._queue))] if self._queue else None
                if last is not None and last.path is None and last.data is not None and last.what == path and last.loop is op.loop:
                    last.data.append(data)                   # what waits already takes this piece along: one write
                    return last.ticket
        return self._hand_over(op)

    def run(self, fn, *args, what=None):
        """fn(*args) in its turn, in the thread; awaiting the ticket gives its result. `fn` writes with write_file: it cannot hand over work to the Storage that it holds up.
        `what`: the words a stop-in-progress shows for this work (default: the function name, which is an internal word)."""
        return self._hand_over(_Op(what or getattr(fn, "__name__", str(fn)), lambda: fn(*args)))

    def _hand_over(self, op):
        ticket = self._enqueue(op)
        if op.loop is None:
            ticket.result()
        return ticket

    def _enqueue(self, op):
        if self._worker == threading.get_ident():
            raise RuntimeError("work of the storage thread waits for the storage thread: %s" % op.what)
        with self._lock:
            if op.path is not None:
                older = self._queue.pop(op.path, None)
                if older is not None:
                    op.ticket = older.ticket                 # who waits for the older version waits for this one
                self._unsaved.pop(op.path, None)
                self._newest[op.path] = self._queue[op.path] = op
            else:
                self._n += 1
                self._queue[self._n] = op
            start, self._busy = not self._busy, True
        if start:
            try:
                self._pool.submit(self._work)
            except RuntimeError:                             # the interpreter is ending and gives no thread any more work: it is done here
                self._work()
        return op.ticket

    # ---- reading, waiting

    def read_text(self, path):
        """The newest content, on the disk or on its way there. FileNotFoundError when there is none."""
        path = os.fspath(path)
        with self._lock:
            op = self._newest.get(path)
        if op is None:
            return Path(path).read_text(encoding="utf-8")
        if op.data is GONE:
            raise FileNotFoundError(path)
        return op.data if isinstance(op.data, str) else op.data.decode("utf-8")

    def waiting(self):
        """(how many pieces of work are not done yet, which one the thread is at, for how many seconds), or None when everything is done."""
        with self._lock:
            if not self._busy:
                return None
            what, since = self._at or (next(iter(self._queue.values())).what, time.monotonic())
            return self._left + len(self._queue), what, time.monotonic() - since

    async def settled(self):
        """Everything handed over so far has been carried out, and what is kept from a failure was tried once more. Raises nothing: failures were reported."""
        await self._enqueue(_Op("settled", _nothing))

    def drain(self):
        """`settled()` for code that ends without an event loop. It waits, whoever calls."""
        with self._lock:
            idle = not self._busy and not self._unsaved
        if not idle:
            self._enqueue(_Op("drain", _nothing)).result()

    # ---- the thread

    def _work(self):
        while True:
            with self._lock:
                if not self._queue:
                    self._busy, self._worker, self._left, self._at = False, None, 0, None
                    return
                self._worker = threading.get_ident()
                batch = list(self._unsaved.values()) + list(self._queue.values())
                self._queue, self._unsaved = OrderedDict(), {}
                self._left, self._at = len(batch), (batch[0].what, time.monotonic())
            for i, op in enumerate(batch):
                with self._lock:
                    self._left, self._at = len(batch) - i, (op.what, time.monotonic())
                self._carry_out(op)

    def _carry_out(self, op):
        again = op.ticket.done()                             # a content that was kept from a failure: its waiters know that it failed
        if again and self._newest.get(op.path) is not op:
            return                                           # a newer version was handed over since
        result = error = None
        try:
            result = op.work()
        except Exception as e:  # noqa: BLE001  it goes to the ticket and to on_error
            error = e
        with self._lock:
            if op.path is not None and self._newest.get(op.path) is op:
                if error is not None and op.keep:
                    self._unsaved[op.path] = op
                else:
                    del self._newest[op.path]
        if error is not None and op.loop is not None and not again:        # without a loop the caller gets the exception from the ticket
            try:
                op.loop.call_soon_threadsafe(op.on_error or self.on_error, op.what, error)
            except RuntimeError:                             # that event loop has ended
                log_error(op.what, error)
        if not again:
            if error is None:
                op.ticket.set_result(result)
            else:
                op.ticket.set_exception(error)
