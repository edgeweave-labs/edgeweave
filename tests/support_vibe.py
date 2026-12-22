"""vibe 測試共用：暫時的工作區（普通資料夾，裡面每個小專案是自己的 git repo）、假 agent 的劇本、一個接到假 agent 的 Engine。"""
import asyncio
import atexit
import copy
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from tests.support import ROOT, build
from vibe import config as vconfig
from hub.client import Client
from hub.stack import Stack
from plugins import sources as plugin_sources
from vibe.engine import Engine

PY = "/usr/bin/python3"
EPAPER_ID = "waveshare-esp32-s3-epaper-1.54g"          # the two boards the tests simulate on (fixtures: tests/fixtures/boards, boards/)
C6_ID = "waveshare-esp32-c6-touch-lcd-1.83"
PHYS = {"phys-epaper": EPAPER_ID, "phys-c6": C6_ID}                        # the registered "physical devices" of the tests (device records, never connected)


def add_hardware(stack, name, board):
    """A physical device as the Hub remembers it (kind device, the capabilities of the board): enough to be copied; it is never connected."""
    from plugins.library import load_board
    caps = [{"id": c["id"], "kind": c["kind"], "spec": c.get("spec") or {}, "data": {}, "methods": []} for c in load_board(board)["capability"]]
    stack.deployer.data["nodes"][name] = {"kind": "device", "board": board, "caps": caps}


def copy_name(app, source):
    """The name the Hub gives a copy of `source` made for `app` (hub/simfleet.py)."""
    return "%s.%s" % (app[:14], source[-16:].lstrip("-."))
FAKE = str(ROOT / "tests" / "fake_vibe_agent.py")

LUA_OK = '''local weave = require "weave"
local screens = weave.need("screen")
for _, s in ipairs(screens) do
  local res = s:show(weave.layout.big_number(s.spec, { title = "DAYS", value = %(value)s, unit = "d" }))
  if not res.ok then weave.log("螢幕 " .. s.node .. " 拒絕了場景：", res.error) end
end
'''
LUA_BAD = '''local weave = require "weave"
local screens = weave.need("screen")
for _, s in ipairs(screens) do
  local res = s:show({ background = "white", elements = { { kind = "rect", x = 0, y = 0, w = 999, h = 10, color = "black", filled = true } } })
  if not res.ok then weave.log("螢幕 " .. s.node .. " 拒絕了場景：", res.error) end
end
'''
LUA_CRASH = '''local weave = require "weave"
error("boom on purpose")
'''
APP_TOML = '''id = "%(name)s"
summary = "%(summary)s"
tags = ["display"]

[needs.screen]
kind  = "display.scene"
count = "all"
'''


def lua_ok(value=12):
    return LUA_OK % {"value": value}


def app_toml(name, summary="倒數計時器"):
    return APP_TOML % {"name": name, "summary": summary}


_MADE = []


@atexit.register
def _cleanup_workspaces():
    for d in _MADE:
        shutil.rmtree(d, ignore_errors=True)


def make_workspace(parent="/var/tmp"):
    """A temporary workspace: a plain folder (not a git repository) with one other app in it, `other`, which is a repository of its own
    (the neighbour a vibe round must never touch). Returns the path."""
    d = Path(tempfile.mkdtemp(prefix="ew-vibe-test-", dir=parent))
    _MADE.append(d)
    o = d / "neighbour"
    o.mkdir()
    (o / "app.toml").write_text(app_toml("neighbour", "別的小專案"))
    (o / "main.lua").write_text("-- other app\n")
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"], ["git", "commit", "-q", "-m", "init"]):
        subprocess.run(cmd, cwd=o, check=True, capture_output=True)
    return d


def test_config(**limits):
    cfg = vconfig.load()
    cfg["naming"]["enabled"] = False                 # 測試不呼叫真的模型
    cfg["agent"]["argv"] = [PY, FAKE]
    cfg["agent"]["env_drop_prefixes"] = ["CLAUDE_CODE_", "CLAUDECODE"]
    cfg["limits"].update(timeout_seconds=60, max_turns=40, max_fix_attempts=2, max_concurrent_rounds=2)
    cfg["limits"].update(limits)
    return cfg


class TestLink:
    """The engine's way to the Hub in tests: a tool client with the Hub's token (what the workbench's own connection is)."""

    def __init__(self, stack, client):
        self.stack, self.client = stack, client

    async def rpc(self, cap, method, timeout=60.0, **args):
        return await self.client.rpc(self.client.hub_id, cap, method, args, timeout=timeout)

    def address(self):
        return "127.0.0.1", self.stack.hub.port


async def connect_host(stack):
    """The Hub's host services (the live Hub has one host node that lends host.status, photos, Home Assistant, the Chinese text rendering): a simulated host with made-up data."""
    from sim.node import SimNode
    n = SimNode("host-services", "host", stack.token, sandbox=True)
    await n.connect("127.0.0.1", stack.hub.port)
    return n


class DraftHub:
    """A live Hub over a workspace with simulated devices of the given models and a draft of one app on them (what a vibe round has).
    `info` is the narrow connection the agent and the judge use (a scoped token); `hub_file` holds it for `bin/weave`."""

    def __init__(self, root, app, models=None):
        self.root, self.app = Path(root), app
        self.models = list(models if models is not None else [EPAPER_ID, C6_ID])
        self.state_dir = Path(tempfile.mkdtemp(prefix="ew-draft-state-", dir="/var/tmp"))
        self.hub_file = self.state_dir / "agent-hub.json"
        self.stack = self.client = self.info = None
        self.sim_names = []

    async def __aenter__(self):
        from cli import hubfile
        self.stack = await Stack(self.state_dir, sources=[plugin_sources.workspace_source(self.root)]).start()
        self.client = Client("draft-hub-test", "cli", [], self.stack.token)
        await self.client.connect("127.0.0.1", self.stack.hub.port)
        await self.client.watch_directory()
        self.host = await connect_host(self.stack)
        for m in self.models:
            r = await self.rpc("devices", "sim_add", owner=self.app, board=m)
            assert r["ok"], r
            self.sim_names.append(r["device"]["name"])
        r = await self.rpc("deploy", "draft_start", app=self.app)
        assert r["ok"], r
        tok = await self.rpc("deploy", "draft_token", app=self.app)
        self.info = {"host": "127.0.0.1", "port": self.stack.hub.port, "token": tok["token"], "pid": os.getpid()}
        hubfile.write(self.info, self.hub_file)
        return self

    async def rpc(self, cap, method, **args):
        return await self.client.rpc(self.client.hub_id, cap, method, args, timeout=60)

    async def __aexit__(self, *a):
        await self.client.close()
        await self.host.close()
        await self.stack.stop()
        shutil.rmtree(self.state_dir, ignore_errors=True)


class VibeEnv:
    """async with VibeEnv(case) as env：env.engine、env.root、env.stack（live Hub：模擬裝置和草稿都在裡面）、env.script([...每次呼叫的步驟...])。"""

    def __init__(self, case, **limits):
        build("build/libweave_scene.so")
        build("build/weave-rt")
        self.case = case
        self.limits = limits
        self.root = make_workspace()
        self.events = []
        self.script_path = self.root / "out" / "fake-script.json"
        self.engine = self.stack = self.client = None
        self.state_dir = Path(tempfile.mkdtemp(prefix="ew-vibe-state-", dir="/var/tmp"))

    def script(self, *calls, app=None):
        """每次呼叫 agent 的步驟。app＝只給這個小專案用（其他小專案照原本的劇本）。"""
        self.script_path.parent.mkdir(exist_ok=True)
        data = json.loads(self.script_path.read_text()) if self.script_path.exists() else {"calls": [], "apps": {}}
        if app:
            data["apps"][app] = [list(c) for c in calls]
        else:
            data["calls"] = [list(c) for c in calls]
        self.script_path.write_text(json.dumps(data, ensure_ascii=False))

    async def __aenter__(self):
        os.environ["FAKE_SCRIPT"] = str(self.script_path)
        self.stack = await Stack(self.state_dir, sources=[plugin_sources.workspace_source(self.root)]).start()
        self.host = await connect_host(self.stack)
        self.client = Client("vibe-test", "cli", [], self.stack.token)
        await self.client.connect("127.0.0.1", self.stack.hub.port)
        await self.client.watch_directory()
        self.engine = Engine(self.root, cfg=test_config(**self.limits), code_root=ROOT, broadcast=self.events.append,
                             check_timeout=8.0, hub=TestLink(self.stack, self.client))
        for name, board in PHYS.items():
            add_hardware(self.stack, name, board)
        self.engine.physical_devices = lambda: [{"name": n, "board": b} for n, b in PHYS.items()]      # as if these two devices were registered: a new app starts on copies of them
        return self

    async def __aexit__(self, *a):
        await self.engine.close()
        await self.client.close()
        await self.host.close()
        await self.stack.stop()
        os.environ.pop("FAKE_SCRIPT", None)
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.state_dir, ignore_errors=True)

    async def wait_idle(self, name, timeout=60, statuses=("idle", "failed", "waiting", "needs_platform", "stopped")):
        end = asyncio.get_running_loop().time() + timeout
        p = self.engine.proj(name)
        while asyncio.get_running_loop().time() < end:
            if p.status in statuses and (p.worker is None or p.worker.done()):
                return p.status
            await asyncio.sleep(0.1)
        raise AssertionError("等不到 %s 結束（狀態 %s）" % (name, p.status))

    def git(self, *args, app="countdown"):
        """git in the app's own repository."""
        return subprocess.run(["git", *args], cwd=self.root / app, capture_output=True, text=True, check=True).stdout
