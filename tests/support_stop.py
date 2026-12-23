"""A real Live Hub process and who stops it: what systemd does at a stop, as far as the tests need it (one test runs under the real systemd: tests/test_hub_stop.py).

systemd sends SIGTERM and waits for a limit. A service that says EXTEND_TIMEOUT_USEC on its notify socket gets that much more time from that moment; one that is silent is killed when the limit is
over. The disk of the Hub is as slow as the test says (`slow`, tests/slow_disk).
"""
import asyncio
import json
import os
import re
import shutil
import signal
import socket
import sys
import tempfile
import time
from pathlib import Path

from cli import hubfile
from tests.fake_device.node import FakeDevice
from tests.support import ROOT
from tests.support_deploy import MONO, Repo

STORE_TOML = 'id = "%s"\nsummary = "keeps a number"\n[needs.s]\nkind = "display.scene"\ncount = "one"\n'
# Counts, keeps the number and says so afterwards: what the trace says was handed over must be in the file of the app.
STORE_LUA = '''local weave = require "weave"
local s = weave.need("s")
local n = weave.store.get("n") or 0
weave.every(0.2, function()
  n = n + 1
  weave.store.set("n", n)
  weave.log("kept " .. n)
  s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "n " .. n, tier = "small", color = "black" } } })
end)
'''


class LiveHub:
    """`weave hub --production` with its own state folder, workspace and port."""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-stop-", dir="/var/tmp"))
        self.state, self.disk = self.tmp / "state", self.tmp / "disk"
        self.repo = Repo(self.tmp / "ws")
        self.nodes, self.tools, self.proc, self.info, self.said = [], [], None, None, []
        self.notify = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.notify.bind(str(self.tmp / "notify"))
        self.notify.setblocking(False)

    @property
    def argv(self):
        return [sys.executable, str(ROOT / "bin" / "weave"), "hub", "--production", "--state-dir", str(self.state), "--workspace", str(self.repo.root)]

    @property
    def env(self):
        return {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "EDGEWEAVE_LANG": "en", "PYTHONPATH": str(ROOT / "tests" / "slow_disk"), "EDGEWEAVE_TEST_DISK": str(self.disk)}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        for c in self.tools + self.nodes:
            try:
                await asyncio.wait_for(c.close(), 1)
            except Exception:  # noqa: BLE001  the Hub may be gone
                pass
        if self.proc is not None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)               # the apps too
            except ProcessLookupError:
                pass
            await self.proc.wait()
        self.notify.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def start(self):
        with open(self.tmp / "out", "ab") as out:
            self.proc = await asyncio.create_subprocess_exec(*self.argv, env={**self.env, "NOTIFY_SOCKET": str(self.tmp / "notify")}, stdout=out, stderr=out, start_new_session=True)
        return await self.up(lambda: self.proc.returncode is None)

    async def up(self, alive):
        """Wait for the connection file of this start."""
        end = time.monotonic() + 30
        while True:
            self.info = hubfile.read_raw(self.state / "hub.json")
            if self.info:
                return self
            if not alive() or time.monotonic() > end:
                raise AssertionError("the Hub did not start: %s" % self.output())
            await asyncio.sleep(0.05)

    def output(self):
        return (self.tmp / "out").read_text(errors="replace")[-2000:] if (self.tmp / "out").exists() else ""

    async def device(self, name, board=MONO):
        d = FakeDevice(board, name, self.info["token"])
        await d.connect("127.0.0.1", self.info["port"])
        self.nodes.append(d)
        return d

    async def tool(self, name="cli-stop"):
        c = await hubfile.tool_client(self.info, name)
        self.tools.append(c)
        return c

    async def store_apps(self, *names):
        """Install one app per device that keeps a number and changes it all the time. Returns the ids of the app processes."""
        tool = await self.tool("cli-install")
        for n in names:
            self.repo.commit(n, "one", toml=STORE_TOML % n, lua=STORE_LUA)
            await self.device("dev-" + n)
        for r in await asyncio.gather(*(tool.rpc(tool.hub_id, "deploy", "deploy", {"app": n, "nodes": ["dev-" + n], "wait": 0}, timeout=30) for n in names)):
            assert r["ok"], r
        return {e["app"]: e["pid"] for e in self.trace() if e["ev"] == "app_start"}

    def slow(self, seconds):
        """From now on every wait for the disk takes this long."""
        tmp = self.tmp / "disk.new"
        tmp.write_text(str(seconds))
        tmp.replace(self.disk)

    async def stop(self, limit, again=None):
        """Stop as systemd does. Returns ("success" | "timeout" | "exit N", seconds). again: send the signal every so many seconds, as long as the process lives."""
        t0 = time.monotonic()
        end = t0 + limit
        next_signal = t0 + again if again else None
        self.proc.send_signal(signal.SIGTERM)
        while self.proc.returncode is None:
            now = time.monotonic()                                     # before listening: what has arrived by then counts, also when this process did not get a turn for a while
            self._listen()
            end = max([end] + [at + more for at, more, _ in self.said if at >= t0 and more])
            if now > end:
                self.proc.kill()
                await self.proc.wait()
                return "timeout", now - t0
            if next_signal and now >= next_signal:
                self.proc.send_signal(signal.SIGTERM)
                next_signal = now + again
            await asyncio.sleep(0.01)
        self._listen()
        code = self.proc.returncode
        return "success" if code == 0 else "exit %d" % code, time.monotonic() - t0

    def _listen(self):
        """What the Hub said: (when, how much longer it asks for, the whole message)."""
        while True:
            try:
                m = self.notify.recv(4096).decode()
            except BlockingIOError:
                return
            more = re.search(r"^EXTEND_TIMEOUT_USEC=(\d+)$", m, re.M)
            self.said.append((time.monotonic(), int(more.group(1)) / 1e6 if more else 0, m))

    # ---- what is on the disk

    def json(self, *path):
        return json.loads(self.state.joinpath(*path).read_text(encoding="utf-8"))

    def trace(self):
        """The events of the newest start that are in the file."""
        newest = max((self.state / "logs").glob("trace-*.jsonl"))
        return [json.loads(x) for x in newest.read_text(encoding="utf-8").split("\n")[:-1]]

    def handed_over(self, app):
        """The newest number that the app gave the Hub to keep, as far as the trace knows."""
        return max([int(e["msg"].split()[1]) for e in self.trace() if e["ev"] == "app_log" and e.get("app") == app and e["msg"].startswith("kept ")], default=0)
