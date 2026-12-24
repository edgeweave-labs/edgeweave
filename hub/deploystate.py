"""The state folder of the Live Hub: which apps are installed, which version, bound to whom, setting overrides, recently installed versions.
It lives outside the repository and everything survives a restart.

    <state>/state.json        the one state file (written as a whole through hub/storage.py: the event loop never waits for the disk)
    <state>/hub.lock          one Live Hub per state folder (flock); taken before anything else at a start, and the file stays: it marks the folder as one of a Live Hub
    <state>/hub.json          connection info of this run (127.0.0.1, port, token, pid; 0600), read by weave deploy; only the holder of the lock writes it (cli/hubowner.py)
    <state>/versions/<app>/<sha>/   installed versions: the app folder taken out of a git commit (used read-only)
    <state>/evidence/<app>/   pictures read back from devices (PNG)
    <state>/checks/           results of simulation checks (the same version and specification is not run again)
    <state>/logs/             traces (trace-<time>.jsonl, kept for 7 days)

Default ~/.local/state/edgeweave/; the environment variable EDGEWEAVE_STATE_DIR or --state-dir changes it. Tests always use a temporary folder under /var/tmp.
"""
import contextvars
import fcntl
import json
import os
import time
from pathlib import Path

from hub import msg
from hub.storage import Storage, sweep

SCHEMA = 1
LOCK, HUB_FILE = "hub.lock", "hub.json"
TRACE_KEEP_S = 7 * 24 * 3600
_answering = contextvars.ContextVar("state_saves", default=None)       # the call that is being worked on: {"saved": whether it changed the state}


class StateError(msg.Worded):
    pass


class StateLocked(StateError):
    pass


def default_state_dir():
    from plugins import offers
    if offers.folder():                      # a process that runs for other people: never the state folder of the person who runs it
        return offers.folder() / "state"
    env = os.environ.get("EDGEWEAVE_STATE_DIR")
    return Path(env).expanduser() if env else Path.home() / ".local" / "state" / "edgeweave"


def is_hub_file(path):
    """Is this the place of the connection file of a Live Hub, whether that Hub runs, starts or is stopped?"""
    path = Path(path)
    return path.name == HUB_FILE and (path.parent / LOCK).exists()


def empty_state():
    return {"schema": SCHEMA, "deployments": {}, "nodes": {}, "seq": 0, "schedules": {}, "device_apps": {}, "sims": {}}


class StateDir:
    def __init__(self, path=None):
        self.path = Path(path).expanduser() if path else default_state_dir()
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        for sub in ("versions", "evidence", "checks", "logs"):
            (self.path / sub).mkdir(exist_ok=True, mode=0o700)
        self._lock_fd = None
        self.storage = Storage()           # a Deployer puts the Hub's here: one order for all files of the Hub
        self._last_save = None             # the ticket of the newest save

    # ---- 路徑

    @property
    def state_file(self):
        return self.path / "state.json"

    @property
    def hub_file(self):
        return self.path / HUB_FILE

    def version_dir(self, app, sha):
        return self.path / "versions" / app / sha

    def evidence_dir(self, app):
        return self.path / "evidence" / app

    def check_file(self, key):
        return self.path / "checks" / (key + ".json")

    def new_trace_path(self):
        logs = self.path / "logs"
        p = logs / ("trace-%s.jsonl" % time.strftime("%Y%m%d-%H%M%S"))
        cutoff = time.time() - TRACE_KEEP_S
        for f in logs.glob("trace-*.jsonl"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass
        return p

    # ---- 鎖

    def lock(self):
        """One Hub per state folder. When the lock is taken, say who holds it."""
        fd = os.open(self.path / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            who = ""
            try:
                who = os.pread(fd, 64, 0).decode().strip()
            except OSError:
                pass
            os.close(fd)
            raise StateLocked(msg.M("state.locked", path=self.path, who=who or msg.M("state.unknown"))) from None
        os.ftruncate(fd, 0)
        os.pwrite(fd, str(os.getpid()).encode(), 0)
        self._lock_fd = fd

    def unlock(self):
        if self._lock_fd is not None:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
                os.close(self._lock_fd)
            except OSError:
                pass
            self._lock_fd = None

    def sweep(self):
        """At the start of a Hub: what was half gone when the last one was killed (hub/storage.py `remove_folder`)."""
        versions = self.path / "versions"
        self.storage.run(sweep, [*(self.path / x for x in ("nodes", "nodes-removed", "evidence")), versions, *versions.glob("*")])

    # ---- 讀寫

    def load(self):
        """Returns the state dict. No file = a brand new Live Hub. A broken file or a newer format is an error, never a silent restart (that would make everything live disappear)."""
        p = self.state_file
        if not p.exists():
            return empty_state()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise StateError(msg.M("state.unreadable", path=p, err=e)) from None
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            raise StateError(msg.M("state.schema", path=p, found=repr(isinstance(data, dict) and data.get("schema")), known=SCHEMA))
        for k, v in empty_state().items():
            data.setdefault(k, v)
        return data

    def save(self, data):
        """Hand the state over as it is now. It returns at once on the event loop; the ticket says when it is on the disk (hub/storage.py). A save that fails is tried again with the next write."""
        ticket = self.storage.put(self.state_file, json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), keep=True)
        self._last_save = ticket
        call = _answering.get()
        if call is not None:
            call["saved"] = True
        return ticket

    async def kept(self, work, reads=False):
        """Await `work` (what a tool asked for) and then until the state it saved is on the disk: an answer "done" is only given for what a restart will find. The answer
        may name what another task saved meanwhile (the picture read back after an install), so it is the newest state that has to be there. Work that saved
        nothing is answered at once, however slow the disk is, and so is a question (`reads`), which may note something on the side but promises nothing.
        Raises StateError when the state could not be stored."""
        if reads:
            return await work
        call = {"saved": False}
        token = _answering.set(call)
        try:
            result = await work
        finally:
            _answering.reset(token)
        if call["saved"]:
            try:
                await self._last_save
            except OSError as e:
                raise StateError(msg.M("state.not_stored", path=self.state_file, err=e)) from e
        return result
