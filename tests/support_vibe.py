"""vibe 測試共用：暫時的工作區（git repo）、假 agent 的劇本、一個接到假 agent 的 Engine。"""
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
from vibe.engine import Engine

PY = "/usr/bin/python3"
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
    """一個暫時的 git repo：有 apps/、.gitignore（out/）、已經有一個 initial commit。回傳路徑。"""
    d = Path(tempfile.mkdtemp(prefix="ew-vibe-test-", dir=parent))
    _MADE.append(d)
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "config", "user.name", "test"], ["git", "config", "user.email", "t@example.com"]):
        subprocess.run(cmd, cwd=d, check=True, capture_output=True)
    (d / ".gitignore").write_text("out/\n")
    (d / "apps").mkdir()
    (d / "apps" / ".keep").write_text("")
    (d / "hub").mkdir()
    (d / "hub" / "platform.py").write_text("# platform file\n")
    subprocess.run(["git", "add", "-A"], cwd=d, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=d, check=True, capture_output=True)
    return d


def test_config(**limits):
    cfg = vconfig.load()
    cfg["naming"]["enabled"] = False                 # 測試不呼叫真的模型
    cfg["agent"]["argv"] = [PY, FAKE]
    cfg["agent"]["env_drop_prefixes"] = ["CLAUDE_CODE_", "CLAUDECODE"]
    cfg["limits"].update(timeout_seconds=60, max_turns=40, max_fix_attempts=2, max_concurrent_rounds=2, max_fields=4)
    cfg["limits"].update(limits)
    return cfg


class VibeEnv:
    """async with VibeEnv(case) as env：env.engine、env.root、env.script([...每次呼叫的步驟...])。"""

    def __init__(self, case, **limits):
        build("build/libweave_scene.so")
        build("build/weave-rt")
        self.case = case
        self.limits = limits
        self.root = make_workspace()
        self.events = []
        self.script_path = self.root / "out" / "fake-script.json"
        self.engine = None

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
        self.engine = Engine(self.root, cfg=test_config(**self.limits), code_root=ROOT, broadcast=self.events.append,
                             check_timeout=8.0)
        return self

    async def __aexit__(self, *a):
        await self.engine.close()
        os.environ.pop("FAKE_SCRIPT", None)
        shutil.rmtree(self.root, ignore_errors=True)

    async def wait_idle(self, name, timeout=60, statuses=("idle", "failed", "waiting", "needs_platform", "stopped")):
        end = asyncio.get_running_loop().time() + timeout
        p = self.engine.proj(name)
        while asyncio.get_running_loop().time() < end:
            if p.status in statuses and (p.worker is None or p.worker.done()):
                return p.status
            await asyncio.sleep(0.1)
        raise AssertionError("等不到 %s 結束（狀態 %s）" % (name, p.status))

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, check=True).stdout
