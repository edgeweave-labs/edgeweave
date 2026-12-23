"""Run as a program: every kind of file work that the Hub does, killed at every step of it. Prints what was not whole afterwards as JSON (tests/test_killed.py).

A step is what the kernel does in one go: half of a write, a wait for the disk, a rename, a file or a folder that goes away. For each step a copy of the folder is changed by a child that is killed
(SIGKILL) at exactly this step. Then the folder is read the way the Hub reads it: the old version or the new one, never a part. Then the same change is made again, as the next Hub does."""
import asyncio
import builtins
import json
import os
import shutil
import signal
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tests  # noqa: E402,F401
from cli import hubfile  # noqa: E402
from hub import debuglog, nodehealth, opslog, triallog  # noqa: E402
from hub.deploysrc import extract  # noqa: E402
from hub.deploystate import StateDir, empty_state  # noqa: E402
from hub.ownerdevices import OwnerDevices  # noqa: E402
from hub.stack import Stack  # noqa: E402
from hub.storage import Storage  # noqa: E402
from tests.support_deploy import Repo  # noqa: E402

SCREEN = {"width": 200, "height": 200, "palette": ["white", "black"]}


class Steps:
    """Counts the steps of this process from `arm()` on, and kills it at step `at` (0: never)."""

    def __init__(self, at):
        self.at, self.n, self.armed = at, 0, False

    def arm(self):
        self.armed = True

    def __call__(self):
        if not self.armed:
            return
        self.n += 1
        if self.n == self.at:
            os.kill(os.getpid(), signal.SIGKILL)

    def install(self):
        def before(fn):
            def f(*a, **kw):
                self()
                return fn(*a, **kw)
            return f
        for name in ("replace", "rename", "unlink", "remove", "rmdir", "mkdir"):
            setattr(os, name, before(getattr(os, name)))
        os.fsync = lambda fd: self()
        real_open, real_fdopen = builtins.open, os.fdopen
        writes = lambda mode: any(c in mode for c in "wa+")            # noqa: E731
        builtins.open = lambda f, mode="r", *a, **kw: self._file(real_open(f, mode, *a, **kw)) if writes(mode) else real_open(f, mode, *a, **kw)
        os.fdopen = lambda fd, mode="r", *a, **kw: self._file(real_fdopen(fd, mode, *a, **kw)) if writes(mode) else real_fdopen(fd, mode, *a, **kw)

    def _file(self, f):
        return _InHalves(f, self)


class _InHalves:
    def __init__(self, f, step):
        self._f, self._step = f, step

    def write(self, data):
        half = len(data) // 2
        self._f.write(data[:half])
        self._f.flush()
        self._step()
        self._f.write(data[half:])
        self._f.flush()
        self._step()
        return len(data)

    def __getattr__(self, name):
        return getattr(self._f, name)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self._f.close()


# ---- the kinds of work: before(dir) makes the folder, change(dir, arm) changes it, whole(dir) says "old" or "new", or raises

def rows(got, old, new):
    assert got in (old, new), got
    return "new" if got == new else "old"


class State:
    def before(self, d):
        StateDir(d).save({**empty_state(), "seq": 1, "nodes": {"n%d" % i: 1 for i in range(300)}}).result()

    def change(self, d, arm):
        s = StateDir(d)
        arm()
        s.save({**empty_state(), "seq": 2, "nodes": {"n%d" % i: 2 for i in range(300)}}).result()

    def whole(self, d):
        data = StateDir(d).load()
        return rows(({data["seq"]}, set(data["nodes"].values())), ({1}, {1}), ({2}, {2}))


class Operations:
    """A log that grows: the line that was being written is not there, and it does not take the next one with it."""

    def _log(self, d):
        return opslog.OpsLog(SimpleNamespace(storage=Storage(), ops=None), d)

    def before(self, d):
        self._log(d)._append("a", {"method": "one"})

    def change(self, d, arm):
        log = self._log(d)
        arm()
        log._append("a", {"method": "two", "error": "太暗了" * 40})

    def whole(self, d):
        got = [r["method"] for r in opslog.read(d, "a")]
        assert got[0] == "one" and set(got[1:]) <= {"two"}, got
        return "old" if len(got) == 1 else "new"


class Resets:
    def before(self, d):
        nodehealth._append(d, "a", {"key": "1", "t": 1}, 2)

    def change(self, d, arm):
        arm()
        nodehealth._append(d, "a", {"key": "2", "t": 2}, 2)
        nodehealth._update(d, "a", "2", {"decoded": "x" * 500})

    def whole(self, d):
        got = [(r["key"], "decoded" in r) for r in nodehealth.read_resets(d, "a")]
        assert got in ([("1", False)], [("1", False), ("2", False)], [("1", False), ("2", True)], [("2", True), ("2", False)], [("2", False), ("2", True)], [("2", True), ("2", True)]), got
        return "old" if len(got) == 1 else "new"


class Logs:
    """The log of a device and the list of them: what the list names is there."""

    def __init__(self, mod, read, max_entries=2):
        self.mod, self.read, self.max = mod, read, max_entries

    def _store(self, d, key):
        self.mod._store(d, "a", {"key": key}, "line of %s\n" % key * 50, self.max)

    def before(self, d):
        for k in ("k1", "k2"):
            self._store(d, k)

    def change(self, d, arm):
        arm()
        self._store(d, "k3")

    def whole(self, d):
        got = [r["key"] for r in self.read(d, "a")]
        for k in got:
            assert self.mod.read_log(d, "a", k) == ["line of %s" % k] * 50, (got, k)
        return rows(got, ["k1", "k2"], ["k2", "k3"])


class Picture:
    """The picture of a device that is read back again and again under the same name."""

    def _png(self, d):
        return Path(d) / "evidence" / "app" / "p.png"

    def _store(self, d, v):
        from hub import deploy
        deploy.store_picture(self._png(d), {**SCREEN, "pixels": bytes((i * 7919 + v) % 5 % 2 for i in range(40000))})

    def before(self, d):
        self._store(d, 0)

    def change(self, d, arm):
        arm()
        self._store(d, 1)

    def whole(self, d):
        from PIL import Image
        with Image.open(self._png(d)) as im:
            im.load()
            return rows((im.size, im.getpixel((0, 0))), ((200, 200), (255, 255, 255)), ((200, 200), (0, 0, 0)))


class Version:
    """An app version that is taken out of git, and one that goes away. A folder that is there has all files: `extract` leaves it alone."""

    def before(self, d):
        r = Repo(Path(d) / "ws")
        (Path(d) / "sha").write_text(r.commit("app", "one", toml='id = "app"\nsummary = "x"\n', lua="-- x\n" * 300, extra={"README.md": "x", **{"lib/%d.lua" % i: "-- %d\n" % i * 100 for i in range(4)}}))
        self._extract(d)

    def _dest(self, d):
        return Path(d) / "versions" / "app" / (Path(d) / "sha").read_text()

    def _extract(self, d):
        extract(Repo(Path(d) / "ws").loc("app"), (Path(d) / "sha").read_text(), self._dest(d))

    def change(self, d, arm):
        from hub.storage import remove_folder
        arm()
        remove_folder(self._dest(d))
        self._extract(d)

    def whole(self, d):
        dest = self._dest(d)
        if not dest.exists():
            return "old"
        self._extract(d)                                   # what an install of this version does
        files = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
        assert files == ["README.md", "app.toml"] + ["lib/%d.lua" % i for i in range(4)] + ["main.lua"], files
        assert all(len((dest / "lib" / ("%d.lua" % i)).read_text()) == 500 for i in range(4))
        return "new"


class Owner:
    def before(self, d):
        OwnerDevices(["a", "b"], d)._remember("a", "k1")

    def change(self, d, arm):
        o = OwnerDevices(["a", "b"], d)
        arm()
        o._remember("b", "k2")

    def whole(self, d):
        o = OwnerDevices(["a", "b"], d)
        assert o.problem is None, o.problem
        return rows(o.known, {"a": "k1"}, {"a": "k1", "b": "k2"})


class Connection:
    """hub.json, which the tools read."""

    def before(self, d):
        hubfile.write({"port": 1, "pid": 1, "token": "x" * 200}, Path(d) / "hub.json")

    def change(self, d, arm):
        arm()
        hubfile.write({"port": 2, "pid": 2, "token": "y" * 200}, Path(d) / "hub.json")

    def whole(self, d):
        got = hubfile.read_raw(Path(d) / "hub.json")
        assert got is not None and got["token"] in ("x" * 200, "y" * 200)
        return "old" if got["port"] == 1 else "new"


class Device:
    """A device is removed (and restored): the state file and the folder with its records say the same after the next start."""

    def __init__(self, method):
        self.method = method

    def _run(self, d, work):
        async def go():
            stack = await Stack(d, sources=[]).start()
            try:
                return await work(stack.control.extensions["devices"])
            finally:
                await stack.stop()
        return asyncio.run(go())

    def before(self, d):
        StateDir(d).save({**empty_state(), "nodes": {"a": {"board": "x", "caps": [{"id": "c", "kind": "sense.battery", "spec": {}, "data": ["value"], "methods": []}], "label": "Kitchen"}}}).result()
        nodehealth._append(d, "a", {"key": "1", "t": 1}, 9)
        if self.method == "restore":
            assert self._run(d, lambda dev: dev.m_remove({"node": "a"}))["ok"]

    def change(self, d, arm):
        async def work(dev):
            there = "a" in dev.d.data["nodes"]
            if there != (self.method == "remove"):
                return                                     # the change was already whole
            arm()
            r = await getattr(dev, "m_" + self.method)({"node": "a"})
            assert r["ok"], r
        self._run(d, work)

    def whole(self, d):
        async def work(dev):
            await dev.hub.storage.settled()
            there, waits = "a" in dev.d.data["nodes"], "a" in dev.removed
            assert there != waits, (there, waits)
            assert len(nodehealth.read_resets(d, "a")) == (1 if there else 0), "the records are not with the device"
            assert dev._stash("a").is_dir() == waits, "the records of the removed device are not where a restore looks for them"
            return "new" if waits == (self.method == "remove") else "old"
        return self._run(d, work)


KINDS = {"state": State(), "operations": Operations(), "resets": Resets(), "debug logs": Logs(debuglog, debuglog.read_sessions), "trial logs": Logs(triallog, triallog.read_trials),
         "picture": Picture(), "version": Version(), "owner devices": Owner(), "connection file": Connection(), "remove a device": Device("remove"), "restore a device": Device("restore")}


def child(fn):
    """Run fn() in a process of its own: ("killed" | "done" | the error, what it returned)."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        try:
            out = {"ok": fn()}
        except BaseException as e:  # noqa: BLE001
            out = {"error": "%s: %s" % (type(e).__name__, e), "at": traceback.format_exc()[-600:]}
        os.write(w, json.dumps(out).encode())
        os._exit(0)
    os.close(w)
    data = b""
    while chunk := os.read(r, 65536):
        data += chunk
    os.close(r)
    _, status = os.waitpid(pid, 0)
    return json.loads(data) if data else {"killed": os.WTERMSIG(status) if os.WIFSIGNALED(status) else -1}


def sweep(kind, tmp):
    """{"steps", "old", "new", "bad": [what was not whole]}"""
    base, seen, bad, n = tmp / "base", {"old": 0, "new": 0}, [], 0
    base.mkdir(parents=True)
    got = child(lambda: kind.before(base))
    assert "ok" in got, got

    def change(d, at):
        steps = Steps(at)
        steps.install()
        kind.change(d, steps.arm)
        return steps.n
    while True:
        n += 1
        d = tmp / str(n)
        shutil.copytree(base, d)
        got = child(lambda: change(d, n))
        if "error" in got:
            bad.append("step %d: the change itself: %s" % (n, got["error"]))
            break
        over = "ok" in got                                 # fewer steps than n: it was not killed
        for what, want in (("after the kill", None), ("after the next try", "new")):
            if want and not over:
                again = child(lambda: change(d, 0))
                if "error" in again:
                    bad.append("step %d, the next try: %s" % (n, again["error"]))
                    break
            res = child(lambda: kind.whole(d))
            if "error" in res or (want and res["ok"] != want):
                bad.append("step %d, %s: %s" % (n, what, res.get("error") or res))
                break
            if not want:
                seen[res["ok"]] += 1
        shutil.rmtree(d, ignore_errors=True)
        if over:
            break
    return {"steps": n - 1, **seen, "bad": bad}


def main(names):
    tmp = Path(tempfile.mkdtemp(prefix="edgeweave-kill-", dir="/var/tmp"))
    try:
        out = {}
        for i, name in enumerate(names or KINDS):
            t = time.monotonic()
            out[name] = {**sweep(KINDS[name], tmp / str(i)), "seconds": round(time.monotonic() - t, 1)}
        print(json.dumps(out))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main(sys.argv[1:])
