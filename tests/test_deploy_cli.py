"""bin/weave hub --production 與 bin/weave deploy：真的起一個正式場行程、用指令操作（裝置是在測試行程裡的假裝置）。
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

from hub import platformid
from tests.fake_device.node import FakeDevice
from tests.support import ROOT, build
from tests.support_env import FakeClock
from tests.support_deploy import HOST, photos_for

EPAPER = "sim-spectra6-800x480"           # the example photo app needs a screen that accepts images

WEAVE = [sys.executable, str(ROOT / "bin" / "weave")]
ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "EDGEWEAVE_STATE_DIR": "/nonexistent-must-not-be-used", "EDGEWEAVE_LANG": "en"}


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
    return photos_for()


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
        host = FakeDevice(HOST, "host", prod.info["token"], clock=clock, photos=usage_for(clock))
        await host.connect("127.0.0.1", prod.info["port"])
        out.append(host)
        for n in names:
            node = FakeDevice(EPAPER, n, prod.info["token"], clock=clock)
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
                self.assertEqual(prod.info["platform"], platformid.identity())
                self.assertEqual(oct((self.state / "hub.json").stat().st_mode & 0o777), "0o600")
                nodes = await self.nodes(prod)
                # 還沒有上線的：看得到未安裝區（有哪些小專案、能不能上線）
                code, out, _ = await weave("deploy", "status", state=self.state)
                self.assertEqual(code, 0)
                self.assertIn("not installed", out)
                self.assertIn("photo-example", out)
                # 裝置：種類分得清
                code, j = await weave_json("deploy", "nodes", state=self.state)
                kinds = {n["name"]: (n["kind"], n["real_device"]) for n in j["nodes"]}
                self.assertEqual(kinds, {"host": ("sim", False), "e1": ("sim", False)})
                code, out, _ = await weave("deploy", "nodes", state=self.state)
                self.assertIn("Simulated device", out)
                # 上線前檢查：含模擬檢查
                code, j = await weave_json("deploy", "check", "photo-example", "--to", "e1", state=self.state)
                self.assertEqual(code, 0, j)
                self.assertEqual(j["sim_check"]["state"], "skipped")                 # nothing here to try it on (plugins/tryout.py)
                # 不符合的裝置：被擋下、說原因、退出碼不是 0
                code, out, err = await weave("deploy", "photo-example", "--to", "host", state=self.state)
                self.assertEqual(code, 1)
                self.assertIn("This device has no screen", out)
                # 上線
                code, j = await weave_json("deploy", "photo-example", "--to", "e1", state=self.state)
                self.assertEqual(code, 0, j)
                d = j["deployment"]
                self.assertEqual((d["app"], d["state"]), ("photo-example", "running"))
                ev = d["targets"][0]["evidence"]
                self.assertEqual(ev["sha256"], nodes[1].providers["screen"].m_snapshot({})["sha256"])
                self.assertFalse(ev["real_device"])
                code, out, _ = await weave("deploy", "status", state=self.state)
                for word in ("photo-example", "Running", "Simulated device", "node_id", "boot_id", "sha256", "not a physical-device result", "Permissions: read data, control outputs"):
                    self.assertIn(word, out)
                # 已經有人用：說現在是誰在用，帶 --replace 才換
                code, out, _ = await weave("deploy", "comfort", "--to", "e1", "--wait", "3", state=self.state)
                self.assertEqual(code, 1)
                self.assertIn("is used by photo-example right now", out)
                self.assertIn("--replace", out)
                # 設定覆寫、停止、重試
                code, out, _ = await weave("deploy", "set", "photo-example", "interval_minutes=30", state=self.state)
                self.assertEqual(code, 0, out)
                self.assertIn("interval_minutes=30", out)
                code, out, _ = await weave("deploy", "set", "photo-example", "nope=1", state=self.state)
                self.assertEqual(code, 1)
                code, out, _ = await weave("deploy", "stop", "photo-example", state=self.state)
                self.assertEqual(code, 0)
                self.assertIn("Stopped", out)
                code, j = await weave_json("deploy", "retry", "photo-example", state=self.state)
                self.assertEqual((code, j["deployment"]["state"]), (0, "running"))
                code, out, _ = await weave("deploy", "versions", "photo-example", state=self.state)
                self.assertEqual(code, 0)
                self.assertIn("<- installed", out)
                code, out, _ = await weave("deploy", "rollback", "photo-example", state=self.state)
                self.assertEqual(code, 1)
                self.assertIn("only one version was ever installed", out)
                # 一個狀態目錄只能有一個正式場
                code, out, err = await weave("hub", "--production", state=self.state)
                self.assertEqual(code, 1)
                self.assertIn("is already used by a Live Hub", err)

                # 重啟正式場：狀態還在，裝置重新連上之後自動接回
                before = (await weave_json("deploy", "status", "photo-example", state=self.state))[1]["deployments"][0]
                for n in nodes:
                    await n.close()
                await prod.stop()
                self.assertFalse((self.state / "hub.json").exists())
                code, out, err = await weave("deploy", "status", state=self.state)
                self.assertEqual(code, 1)
                self.assertIn("start the live Hub first", err)
                await prod.start()
                nodes = await self.nodes(prod)
                for _ in range(100):
                    code, j = await weave_json("deploy", "status", "photo-example", state=self.state)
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

    def test_remove_words_and_arguments(self):
        import argparse
        from unittest import mock
        from cli import deploy
        from cli.report import Report
        ap = argparse.ArgumentParser()
        deploy.add_parser(ap.add_subparsers())
        sent = []

        async def rpc(a, method, args, **kw):
            sent.append((method, args))
            return {"ok": True, "message": "done", "reasons": [], "conflicts": [], "needs_confirm": [], "deployment": None}
        for words, want in ((["remove", "a"], {"app": "a"}), (["remove", "a", "--to", "e1", "--to", "e2"], {"app": "a", "nodes": ["e1", "e2"]}), (["remove", "a", "--delete-data"], {"app": "a", "delete_data": True})):
            with mock.patch.object(deploy, "rpc", rpc), mock.patch("builtins.print"):
                a = ap.parse_args(["deploy", *words])
                a.json = True
                deploy.run(a, None, Report)
            self.assertEqual(sent[-1], ("remove", want))

    def test_screen_schedule_through_the_commands(self):
        """weave deploy schedule：設定（時段蓋不滿會被拒、原因說清楚）、看現況、清除；頁面是 repo 裡已經 commit 的真 app。"""
        async def go():
            prod, nodes = Prod(self.state), []
            try:
                await prod.start()
                clock = FakeClock()
                host = FakeDevice(HOST, "host", prod.info["token"], clock=clock, photos=usage_for(clock))
                await host.connect("127.0.0.1", prod.info["port"])
                e1 = FakeDevice("seeed-reterminal-e1002", "e1", prod.info["token"], clock=clock, deep=False)
                await e1.connect("127.0.0.1", prod.info["port"])
                nodes = [host, e1]
                await asyncio.sleep(0.4)
                sched = ["deploy", "schedule", "e1/screen"]
                code, out, _ = await weave(*sched, state=self.state)                     # 還沒有排程
                self.assertEqual(code, 0)
                self.assertIn("has no schedule", out)
                self.assertIn("--slot", out)
                code, out, err = await weave(*sched, "--slot", "07:00-22:00", state=self.state)       # 寫法不對：還沒問 Hub 就擋下
                self.assertEqual(code, 2)
                self.assertIn("HH:MM-HH:MM=page,page", out + err)
                code, out, _ = await weave(*sched, "--slot", "07:00-21:00=layout-demo", state=self.state)   # 沒蓋滿 24 小時
                self.assertEqual(code, 1)
                self.assertIn("do not cover 24 hours", out)
                self.assertIn("21:00-07:00", out)
                self.assertFalse((self.state / "state.json").exists() and json.loads((self.state / "state.json").read_text()).get("deployments"))
                t = time.localtime()                                  # 「現在」落在兩頁的時段正中間（前後各兩小時），不管測試什麼時候跑
                m = t.tm_hour * 60 + t.tm_min
                a, b = (m - 120) % 1440, (m + 120) % 1440
                day = "%02d:%02d-%02d:%02d" % (a // 60, a % 60, b // 60, b % 60)
                night = "%02d:%02d-%02d:%02d" % (b // 60, b % 60, a // 60, a % 60)
                code, j = await weave_json(*sched, "--slot", day + "=layout-demo,photo-example", "--slot", night + "=layout-demo", state=self.state)
                self.assertEqual(code, 0, j)
                self.assertEqual(sorted(j["deployed"]), ["layout-demo", "photo-example"])
                self.assertEqual(j["schedule"]["keys"], {"prev": "key2", "next": "key1"})     # 板子宣告的 LEFT／RIGHT
                self.assertEqual(j["schedule"]["page_sound"], {"setting": "auto", "active": True})   # E1002 有蜂鳴器：預設響
                code, out, _ = await weave(*sched, state=self.state)
                self.assertEqual(code, 0)
                for word in (day, night, "layout-demo → photo-example", "<- now", "page 1 of 2", "Page keys: key2 previous page, key1 next page",
                             "Page beep: on (low for previous, high for next)"):
                    self.assertIn(word, out)
                code, j = await weave_json("deploy", "status", "photo-example", state=self.state)
                self.assertEqual(j["deployments"][0]["schedules"], ["e1/screen"])
                code, j = await weave_json(*sched, "--slot", day + "=layout-demo,photo-example", "--slot", night + "=layout-demo", "--page-sound", "off", state=self.state)
                self.assertEqual(j["schedule"]["page_sound"], {"setting": "off", "active": False})
                code, out, _ = await weave(*sched, state=self.state)
                self.assertIn("Page beep: off", out)
                code, out, _ = await weave(*sched, "--clear", "--keep", "layout-demo", state=self.state)
                self.assertEqual(code, 0, out)
                self.assertIn("only layout-demo keeps running", out)
                code, out, _ = await weave(*sched, state=self.state)
                self.assertIn("has no schedule", out)
            finally:
                for n in nodes:
                    try:
                        await n.close()
                    except Exception:  # noqa: BLE001
                        pass
                await prod.stop()
        asyncio.run(asyncio.wait_for(go(), 240))

    def test_a_frozen_slot_through_the_commands(self):
        """weave deploy schedule --slot HH:MM-HH:MM=freeze：凍結時段能設定、看得到、存得住；全部凍結被拒。"""
        async def go():
            prod, nodes = Prod(self.state), []
            try:
                await prod.start()
                clock = FakeClock()
                host = FakeDevice(HOST, "host", prod.info["token"], clock=clock, photos=usage_for(clock))
                await host.connect("127.0.0.1", prod.info["port"])
                e1 = FakeDevice("seeed-reterminal-e1002", "e1", prod.info["token"], clock=clock, deep=False)
                await e1.connect("127.0.0.1", prod.info["port"])
                nodes = [host, e1]
                await asyncio.sleep(0.4)
                sched = ["deploy", "schedule", "e1/screen"]
                code, out, _ = await weave(*sched, "--slot", "00:00-24:00=freeze", state=self.state)       # 全部凍結：永遠不會更新，拒絕
                self.assertEqual(code, 1)
                self.assertIn("frozen", out)
                code, out, err = await weave(*sched, "--slot", "01:00-07:00=freeze,layout-demo", state=self.state)   # freeze 不能和頁面混寫
                self.assertEqual(code, 2)
                self.assertIn("reserved word", out + err)
                t = time.localtime()                                  # 「現在」落在凍結時段正中間（前後各兩小時）
                m = t.tm_hour * 60 + t.tm_min
                a, b = (m - 120) % 1440, (m + 120) % 1440
                frozen = "%02d:%02d-%02d:%02d" % (a // 60, a % 60, b // 60, b % 60)
                rest = "%02d:%02d-%02d:%02d" % (b // 60, b % 60, a // 60, a % 60)
                code, j = await weave_json(*sched, "--slot", frozen + "=freeze", "--slot", rest + "=layout-demo", state=self.state)
                self.assertEqual(code, 0, j)
                self.assertEqual(j["deployed"], ["layout-demo"])
                self.assertEqual(sorted(s["freeze"] for s in j["schedule"]["slots"]), [False, True])
                code, out, _ = await weave(*sched, state=self.state)
                self.assertEqual(code, 0)
                for word in (frozen + "  frozen (no refresh)", "<- now", "This slot is frozen", rest + "  layout-demo"):
                    self.assertIn(word, out)
                code, out, _ = await weave(*sched, "--clear", state=self.state)
                self.assertEqual(code, 0, out)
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
