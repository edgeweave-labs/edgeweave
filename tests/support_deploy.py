"""正式場上線的測試環境：暫存工作區（每個測試用的小專案是裡面自己的 git repo）＋正式場 Hub＋Deployer＋工具客戶端＋假裝置。

所有檔案都放 /var/tmp 底下的暫存目錄、結束時刪掉；Hub 只聽 127.0.0.1、port 自動分配；只管自己起的行程。
時間：小專案用虛擬時鐘（env.tick）；Deployer 的牆上時間可以換成假的（env.wall）。
"""
import asyncio
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from hub.quiet import photo_pending
from hub.client import Client
from hub.control import HubControl
from hub.deploy import Deployer
from hub.hub import Hub
from hub.perms import DEVICE_APP, Policy
from hub.trace import Trace
from tests.fake_device.node import FakeDevice
from tests.support import ROOT


def photos_for():
    """A photo library of generated pictures (no real photos, no network) for the host node of a test."""
    from hostnode import photos as photos_mod
    return photos_mod.sandbox_library()

TOKEN = "deploy-test"
EPAPER = "waveshare-esp32-s3-epaper-1.54g"
C6 = "waveshare-esp32-c6-touch-lcd-1.83"
MONO = "sim-mono-128x64"
SPECTRA6 = "sim-spectra6-800x480"        # a screen that accepts images (spec.max_image_bytes); EPAPER (the 200x200 panel) and MONO do not
HOST = "host-services"

def commit_ticker(env, name="wake-ticker"):
    """Commit tests/apps/wake-ticker into the temporary workspace of a ProdEnv: an app that serves sleeping and timer screens with a hint when nothing
    changed (it borrows host.status; give the host node a fixed host_status so the content only changes when a test changes it)."""
    src = ROOT / "tests" / "apps" / "wake-ticker"
    return env.repo.commit(name, "wake-ticker", toml=(src / "app.toml").read_text(encoding="utf-8"), lua=(src / "main.lua").read_text(encoding="utf-8"))


SHOW_TOML = 'id = "%s"\nsummary = "測試用的小專案"\n[needs.s]\nkind = "display.scene"\ncount = "all"\n'
SHOW_LUA = '''local weave = require "weave"
local screens = weave.need("s")
for _, s in ipairs(screens) do
  s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "%s", tier = "small", color = "black" } } })
end
weave.log("hello %s")
'''
# 先畫一張好的，之後每 60 虛擬秒就出一次錯
BAD_LUA = '''local weave = require "weave"
local screens = weave.need("s")
for _, s in ipairs(screens) do
  s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "good", tier = "small", color = "black" } } })
end
weave.every(60, function() error("boom") end)
'''
# 每 60 虛擬秒換一張字更多的畫面（用來看「小專案有在動」）
TICK_LUA = '''local weave = require "weave"
local screens = weave.need("s")
local n = 0
weave.every(60, function()
  n = n + 1
  for _, s in ipairs(screens) do
    s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "tick " .. n, tier = "small", color = "black" } } })
  end
end)
'''
REJECT_LUA = '''local weave = require "weave"
local screens = weave.need("s")
for _, s in ipairs(screens) do
  s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "good", tier = "small", color = "black" } } })
end
weave.every(60, function()
  for _, s in ipairs(screens) do
    s:show({ background = "white", elements = { { kind = "text", x = 4000, y = 4, text = "off screen", tier = "small", color = "black" } } })
  end
end)
'''

_GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


class FakeWall:
    """Deployer 的牆上時鐘（睡眠提示的預計醒來時間、「失聯」的判斷用）。"""

    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class Repo:
    """A temporary workspace: a plain folder (not a repository); every app in it is a git repository of its own."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def app_dir(self, app):
        return self.root / app

    def loc(self, app):
        """The plugins.sources.AppLoc of an app of this workspace (what hub.deploysrc takes)."""
        from plugins import sources as plugin_sources
        return plugin_sources.workspace_source(self.root).loc_for(self.root / app)

    def git(self, app, *args):
        r = subprocess.run(["git", "-C", str(self.root / app)] + list(args), capture_output=True, text=True,
                           env={**os.environ, **_GIT_ENV})
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    def write(self, app, toml=None, lua=None, extra=None):
        d = self.root / app
        if not (d / ".git").exists():
            d.mkdir(parents=True, exist_ok=True)
            self.git(app, "init", "-q", "-b", "main")
        if toml is not None:
            (d / "app.toml").write_text(toml, encoding="utf-8")
        if lua is not None:
            (d / "main.lua").write_text(lua, encoding="utf-8")
        for name, text in (extra or {}).items():
            (d / name).parent.mkdir(parents=True, exist_ok=True)
            (d / name).write_text(text, encoding="utf-8")

    def commit(self, app, msg, **kw):
        """寫入並 commit（在這個 app 自己的 repo），回傳完整 sha。"""
        self.write(app, **kw)
        self.git(app, "add", "-A")
        self.git(app, "commit", "-q", "-m", msg)
        return self.git(app, "rev-parse", "HEAD")

    def show_app(self, app, word, msg=None, toml=None):
        return self.commit(app, msg or ("%s: %s" % (app, word)), toml=toml or SHOW_TOML % app, lua=SHOW_LUA % (word, word))


class AppsOfTheTest(Policy):
    """The apps under test run on a simulated device, which has no key to prove, and nothing they reach is real: here an app on any device may make a decision that is the owner's. What the live Hub
    does with such a call is in test_owner_decisions.py; a test that needs that puts a hub.perms.Policy in this one's place."""

    def speaks_for_owner(self, subject):
        return subject.kind == DEVICE_APP or super().speaks_for_owner(subject)


class ProdEnv:
    """正式場。repo＝None 用暫存工作區；repo＝工作區資料夾，或 ROOT（只有平台的範例 app）；取出的是 commit，不是工作目錄。"""

    def __init__(self, repo=None, sim_check=False, state_dir=None, wall=None, **deployer_kw):
        self.tmp = tempfile.mkdtemp(prefix="edgeweave-prod-", dir="/var/tmp")
        self.state_path = Path(state_dir) if state_dir else Path(self.tmp) / "state"
        self.repo = Repo(Path(self.tmp) / "repo") if repo is None else None
        self.repo_path = self.repo.root if self.repo else Path(repo)        # a workspace folder, or ROOT (the platform's examples only)
        self.kw = dict(sim_check=sim_check, virtual_clock=True, debounce=0.05, hold_seconds=3, **deployer_kw)
        self.hub = self.control = self.deployer = self.tool = None
        self.nodes, self.extra_clients = {}, []
        self.wall = wall

    async def __aenter__(self):
        await self._boot()
        return self

    async def _boot(self):
        self.hub = Hub(TOKEN, trace=Trace())
        self.hub.policy = AppsOfTheTest(self.hub.policy.modes)
        await self.hub.start()
        self.control = HubControl(self.hub, Path(self.tmp) / "no-dev-apps")
        kw = dict(self.kw)
        if self.wall is not None:
            kw["clock"] = self.wall
        from plugins import sources as plugin_sources
        if self.repo_path == ROOT:                    # the platform's own repo: its apps are the examples
            kw["sources"] = [plugin_sources.examples_source()]
        else:
            kw["sources"] = [plugin_sources.workspace_source(self.repo_path)]
        self.deployer = Deployer(self.hub, self.state_path, **kw)
        self.control.extensions["deploy"] = self.deployer
        await self.deployer.start()
        self.tool = Client("prod-tool", "cli", [], TOKEN)
        await self.tool.connect("127.0.0.1", self.hub.port)
        await self.tool.watch_directory()

    async def restart(self):
        """正式場重啟：關掉 Hub 與 Deployer（行程停掉、狀態留著），用同一個狀態目錄再起一個。節點要自己重連（reconnect）。"""
        await self.deployer.shutdown()
        for c in [self.tool] + [n.client for n in self.nodes.values() if getattr(n, "client", None)]:
            try:
                await c.close()
            except Exception:  # noqa: BLE001
                pass
        await self.hub.stop()
        self.nodes_old, self.nodes = self.nodes, {}
        await self._boot()

    async def __aexit__(self, *a):
        try:
            await self.deployer.shutdown()
        except Exception:  # noqa: BLE001
            pass
        for c in [self.tool] + self.extra_clients:
            try:
                await c.close()
            except Exception:  # noqa: BLE001
                pass
        for n in list(self.nodes.values()) + list(getattr(self, "nodes_old", {}).values()):
            try:
                await n.close()
            except Exception:  # noqa: BLE001
                pass
        await self.hub.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- 節點

    async def add_node(self, name, board=EPAPER, deep=None, **kw):
        n = FakeDevice(board, name, TOKEN, deep=deep, **kw)
        await n.connect("127.0.0.1", self.hub.port)
        self.nodes[name] = n
        await self.settle()
        return n

    async def cycle(self, name, reason="timer", wait=3.0, linger=0.0):
        r = await self.nodes[name].cycle("127.0.0.1", self.hub.port, reason, wait, linger)
        await self.settle()
        return r

    def _apps_wait_for_input(self):
        """No process of an app has anything left to do: each sleeps until something comes in. (An app is a process of its own. On a busy computer it has its input and not the processor, and
        the Hub sees nothing of that: a moment without events does not mean that it is done.)"""
        for run in self.deployer.runs.values():
            proc = getattr(run.host, "proc", None)
            if proc is None or proc.returncode is not None:
                continue
            try:
                state = Path("/proc/%d/stat" % proc.pid).read_text().rpartition(")")[2].split()[0]
            except (FileNotFoundError, ProcessLookupError):
                continue                                   # it has just ended
            if state != "S":
                return False
        return True

    async def settle(self, quiet=0.25, timeout=8.0):
        t0 = asyncio.get_running_loop().time()
        last, since, idle = len(self.hub.trace.events), t0, 0
        while True:
            await asyncio.sleep(0.04)
            now = asyncio.get_running_loop().time()
            n = len(self.hub.trace.events)
            idle = idle + 1 if n == last and self._apps_wait_for_input() else 0
            if n != last:
                last, since = n, now
            elif now - since >= quiet and idle >= 3 and photo_pending(self.hub) <= 0:      # 還有照片在轉（執行緒裡幾百毫秒、Hub 上沒事件）就繼續等；idle：the Hub has read the last words as well
                return
            if now - t0 > timeout:
                raise AssertionError("等了 %.0f 秒 trace 還沒靜下來" % timeout)

    async def wait_for(self, pred, timeout=8.0):
        end = asyncio.get_running_loop().time() + timeout
        while not pred():
            if asyncio.get_running_loop().time() > end:
                raise AssertionError("等不到條件成立")
            await asyncio.sleep(0.03)

    # ---- 呼叫

    async def call(self, method, timeout=60, **args):
        return await self.tool.rpc(self.tool.hub_id, "deploy", method, args, timeout=timeout)

    async def deploy(self, app, nodes=None, **kw):
        if nodes is not None:
            kw["nodes"] = nodes
        kw.setdefault("wait", 8.0)
        return await self.call("deploy", app=app, **kw)

    async def status(self, app=None, **kw):
        r = await self.call("status", **({"app": app} if app else {}), **kw)
        return r["deployments"][0] if app else r["deployments"]

    async def shot(self, name):
        n = self.nodes[name]
        return await self.tool.rpc(n.client.node_id, "screen", "snapshot", {})

    async def tick(self, seconds):
        """所有正在跑的小專案的虛擬時鐘往前撥 seconds 秒。"""
        for run in self.deployer.runs.values():
            if run.host is not None:
                run.host.advance(seconds)
        await self.settle()

    def events(self, ev, **match):
        return self.hub.trace.find(ev, **match)
