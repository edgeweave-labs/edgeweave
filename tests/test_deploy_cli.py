"""bin/weave hub --production 與 bin/weave deploy：真的起一個正式場行程、用指令操作（裝置是在測試行程裡的模擬節點）。
只管自己起的行程；Hub 只聽 127.0.0.1、port 自動分配；狀態目錄在 /var/tmp 的暫存目錄。"""
import asyncio
import json
import os
import shutil
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path

from sim import usage as usage_mod
from sim.node import SimNode
from tests.support import ROOT, build
from tests.support_aiq import FIXTURES, TZ_OFFSET, FakeClock
from tests.support_deploy import HOST, EPAPER

WEAVE = [sys.executable, str(ROOT / "bin" / "weave")]
ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "EDGEWEAVE_STATE_DIR": "/nonexistent-must-not-be-used"}


class Prod:
    """一個正式場行程（bin/weave hub --production）。"""

    def __init__(self, state):
        self.state, self.proc, self.info = state, None, None

    async def start(self):
        self.proc = await asyncio.create_subprocess_exec(*WEAVE, "hub", "--production", "--state-dir", str(self.state), env=ENV,
                                                         stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        f = Path(self.state) / "hub.json"
        end = time.monotonic() + 20
        while not f.exists():
            if self.proc.returncode is not None:
                raise AssertionError("正式場沒有起來：%s" % (await self.proc.stderr.read()).decode()[-400:])
            if time.monotonic() > end:
                raise AssertionError("正式場 20 秒內沒有寫出 hub.json")
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)
        self.info = json.loads(f.read_text())
        return self

    async def stop(self):
        if self.proc is not None and self.proc.returncode is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                await asyncio.wait_for(self.proc.wait(), 10)
            except asyncio.TimeoutError:
                self.proc.kill()
                await self.proc.wait()


async def weave(*args, state, expect=None):
    p = await asyncio.create_subprocess_exec(*WEAVE, *args, "--state-dir", str(state), env=ENV,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await asyncio.wait_for(p.communicate(), 120)
    return p.returncode, out.decode(), err.decode()


async def weave_json(*args, state):
    code, out, err = await weave("--json", *args, state=state)
    return code, json.loads(out)


def usage_for(clock):
    runner = usage_mod.FixtureRunner(FIXTURES / "all-ok.json")
    return usage_mod.UsageSource(runner.config, runner=runner, clock=clock, tz_offset_minutes=TZ_OFFSET)


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="edgeweave-cli-", dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = Path(self.tmp) / "state"

    async def nodes(self, prod, names=("e1",)):
        out = []
        clock = FakeClock()
        host = SimNode(HOST, "host", prod.info["token"], clock=clock, usage=usage_for(clock))
        await host.connect("127.0.0.1", prod.info["port"])
        out.append(host)
        for n in names:
            node = SimNode(EPAPER, n, prod.info["token"], clock=clock)
            await node.connect("127.0.0.1", prod.info["port"])
            out.append(node)
        await asyncio.sleep(0.4)
        return out

    def test_the_whole_story_through_the_commands_including_a_restart(self):
        async def go():
            prod, nodes = Prod(self.state), []
            try:
                await prod.start()
                self.assertEqual(prod.info["mode"], "production")
                self.assertEqual(oct((self.state / "hub.json").stat().st_mode & 0o777), "0o600")
                nodes = await self.nodes(prod)
                # 還沒有上線的：看得到未安裝區（有哪些小專案、能不能上線）
                code, out, _ = await weave("deploy", "status", state=self.state)
                self.assertEqual(code, 0)
                self.assertIn("未安裝", out)
                self.assertIn("ai-quota", out)
                # 裝置：種類分得清
                code, j = await weave_json("deploy", "nodes", state=self.state)
                kinds = {n["name"]: (n["kind"], n["real_device"]) for n in j["nodes"]}
                self.assertEqual(kinds, {"host": ("sim", False), "e1": ("sim", False)})
                code, out, _ = await weave("deploy", "nodes", state=self.state)
                self.assertIn("模擬節點", out)
                # 上線前檢查：含模擬檢查
                code, j = await weave_json("deploy", "check", "ai-quota", "--to", "e1", state=self.state)
                self.assertEqual(code, 0, j)
                self.assertEqual(j["sim_check"]["state"], "ran")
                self.assertTrue(j["sim_check"]["ok"])
                # 不符合的裝置：被擋下、說原因、退出碼不是 0
                code, out, err = await weave("deploy", "ai-quota", "--to", "host", state=self.state)
                self.assertEqual(code, 1)
                self.assertIn("這台沒有螢幕", out)
                # 上線
                code, j = await weave_json("deploy", "ai-quota", "--to", "e1", state=self.state)
                self.assertEqual(code, 0, j)
                d = j["deployment"]
                self.assertEqual((d["app"], d["state"]), ("ai-quota", "running"))
                ev = d["targets"][0]["evidence"]
                self.assertEqual(ev["sha256"], nodes[1].providers["screen"].m_snapshot({})["sha256"])
                self.assertFalse(ev["real_device"])
                code, out, _ = await weave("deploy", "status", state=self.state)
                for word in ("ai-quota", "線上運作", "模擬節點", "node_id", "boot_id", "sha256", "不是真機結果", "權限：讀數據、控制輸出"):
                    self.assertIn(word, out)
                # 已經有人用：說現在是誰在用，帶 --replace 才換
                code, out, _ = await weave("deploy", "comfort", "--to", "e1", "--wait", "3", state=self.state)
                self.assertEqual(code, 1)
                self.assertIn("現在是 ai-quota 在用", out)
                self.assertIn("--replace", out)
                # 設定覆寫、停止、重試
                code, out, _ = await weave("deploy", "set", "ai-quota", "interval_minutes=30", state=self.state)
                self.assertEqual(code, 0, out)
                self.assertIn("interval_minutes＝30", out)
                code, out, _ = await weave("deploy", "set", "ai-quota", "nope=1", state=self.state)
                self.assertEqual(code, 1)
                code, out, _ = await weave("deploy", "stop", "ai-quota", state=self.state)
                self.assertEqual(code, 0)
                self.assertIn("已停止", out)
                code, j = await weave_json("deploy", "retry", "ai-quota", state=self.state)
                self.assertEqual((code, j["deployment"]["state"]), (0, "running"))
                code, out, _ = await weave("deploy", "versions", "ai-quota", state=self.state)
                self.assertEqual(code, 0)
                self.assertIn("← 線上", out)
                code, out, _ = await weave("deploy", "rollback", "ai-quota", state=self.state)
                self.assertEqual(code, 1)
                self.assertIn("只上線過一個版本", out)
                # 一個狀態目錄只能有一個正式場
                code, out, err = await weave("hub", "--production", state=self.state)
                self.assertEqual(code, 1)
                self.assertIn("已經有一個正式場 Hub 在用", err)

                # 重啟正式場：狀態還在，裝置重新連上之後自動接回
                before = (await weave_json("deploy", "status", "ai-quota", state=self.state))[1]["deployments"][0]
                for n in nodes:
                    await n.close()
                await prod.stop()
                self.assertFalse((self.state / "hub.json").exists())
                code, out, err = await weave("deploy", "status", state=self.state)
                self.assertEqual(code, 1)
                self.assertIn("沒有在跑的正式場 Hub", err)
                await prod.start()
                nodes = await self.nodes(prod)
                for _ in range(100):
                    code, j = await weave_json("deploy", "status", "ai-quota", state=self.state)
                    if j["deployments"][0]["state"] == "running":
                        break
                    await asyncio.sleep(0.1)
                after = j["deployments"][0]
                self.assertEqual((after["state"], after["version"], after["targets"][0]["node"]), ("running", before["version"], "e1"))
                self.assertEqual(after["settings"]["overrides"], {"interval_minutes": 30})
                self.assertEqual(after["history"], before["history"])
            finally:
                for n in nodes:
                    try:
                        await n.close()
                    except Exception:  # noqa: BLE001
                        pass
                await prod.stop()
        asyncio.run(asyncio.wait_for(go(), 240))

    def test_a_hub_that_is_not_production_has_no_deploy_interface(self):
        from hub.client import RpcError
        from hub.control import HubControl
        from tests.support_async import HubEnv

        async def go():
            async with HubEnv(self) as env:
                HubControl(env.hub, "/var/tmp/none")
                tool = await env.client("tool")
                await tool.watch_directory()
                with self.assertRaises(RpcError) as cm:
                    await tool.rpc(tool.hub_id, "deploy", "status", {})
                self.assertIn("no_such_capability", str(cm.exception))
        asyncio.run(asyncio.wait_for(go(), 30))


if __name__ == "__main__":
    unittest.main()
