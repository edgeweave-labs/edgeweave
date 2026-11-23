"""node_core 的本機入口（node_local_call、node_local_sample）、場景暫存閘門、on_publish 與鎖（SPEC-METALIO §4.1-2、計畫 T2）。

兩組驅動，都不是真機：
- 沒有連線：build/fw/node-local-test（tests/c/node_local_test.c，假平台，net_connect 一律失敗，板子是 3.49 Touch LCD）。
- 連著 Hub：build/fw/edgeweave-node-host-349 當 Hub 的節點，stdin 的 `local`／`sample`／`stats` 指令在同一個行程裡做本機呼叫，
  所以「同一份場景經網路、經本機，畫面與回覆是否相同」能在同一個節點上比。
"""
import asyncio
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from contract import cbor
from hub import ids
from hub.client import Client
from hub.hub import Hub
from tests.support import ROOT, build
from tests.support_aiq import TOKEN
from tests.support_fw import FwNode

LOCAL_TEST = "build/fw/node-local-test"
HOST349 = "build/fw/edgeweave-node-host-349"

SCENE_A = {"background": "white", "elements": [
    {"kind": "rect", "x": 10, "y": 10, "w": 120, "h": 60, "color": "black", "filled": True},
    {"kind": "text", "x": 20, "y": 90, "text": "A", "tier": "medium", "color": "black"}]}
SCENE_B = {"background": "white", "elements": [
    {"kind": "rect", "x": 200, "y": 20, "w": 80, "h": 100, "color": "red", "filled": True},
    {"kind": "text", "x": 300, "y": 30, "text": "B", "tier": "medium", "color": "black"}]}


def hexargs(scene, **extra):
    return cbor.dumps(dict({"scene": scene}, **extra)).hex()


class Driver:
    """node-local-test 的子行程：一行指令、一行 JSON。"""

    def __init__(self):
        self.proc = subprocess.Popen([str(build(LOCAL_TEST))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def send(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def read(self):
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("node-local-test 結束了（%s）" % self.proc.poll())
        return json.loads(line)

    def ask(self, line):
        self.send(line)
        return self.read()

    def sample(self):
        """node_local_sample：回 (on_publish 事件們, sample 那一行)。"""
        self.send("sample")
        events = []
        while True:
            e = self.read()
            if e["event"] == "sample":
                return events, e
            events.append(e)

    def call(self, cap, method, args_hex="-"):
        r = self.ask("call %s %s %s" % (cap, method, args_hex))
        r["map"] = cbor.loads(bytes.fromhex(r["result"])) if r["result"] else None
        return r

    def close(self):
        try:
            self.send("quit")
        except BrokenPipeError:
            pass
        self.proc.stdin.close()
        self.proc.wait(5)
        self.proc.stdout.close()


class WithoutAnyConnection(unittest.TestCase):
    def setUp(self):
        self.d = Driver()
        self.addCleanup(self.d.close)

    def test_local_call_works_without_any_connection(self):
        """net_connect 一律失敗的平台上，本機的 show、背光讀值、電量取樣照常成功。"""
        r = self.d.call("screen", "show", hexargs(SCENE_A))
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["map"], {"ok": True})
        g = self.d.call("backlight", "get")
        self.assertEqual(g["rc"], 0)
        self.assertEqual(g["map"], {"level": 100})
        events, s = self.d.sample()
        self.assertGreaterEqual(s["rc"], 1)
        self.assertEqual(len(events), s["rc"])

    def test_local_show_presents_immediately(self):
        """本機的 show 當場上屏（不等一輪結束）：呼叫返回時面板已經收到，framebuffer 就是新畫面。"""
        blank = self.d.call("screen", "snapshot")
        self.assertEqual(blank["presents"], 0)
        r = self.d.call("screen", "show", hexargs(SCENE_A))
        self.assertEqual(r["presents"], 1)
        self.assertNotEqual(r["fb_sha"], blank["fb_sha"])
        again = self.d.call("screen", "show", hexargs(SCENE_A))                 # 沒變就不刷（同一套決策）
        self.assertEqual(again["fb_sha"], r["fb_sha"])

    def test_local_show_survives_a_failed_cycle(self):
        """沒連線的一輪（連不上、退避）不能把本機剛畫的畫面洗掉。"""
        r = self.d.call("screen", "show", hexargs(SCENE_A))
        c = self.d.ask("cycle")
        self.assertEqual(c["rc"], 0)
        self.assertEqual(c["connected"], 0)
        self.assertEqual(c["fb_sha"], r["fb_sha"])

    def test_unknown_method_is_not_supported_not_crash(self):
        r = self.d.call("screen", "frobnicate")
        self.assertEqual(r["rc"], 0)
        self.assertIs(r["map"]["ok"], False)
        self.assertTrue(r["map"]["error"].startswith("not_supported"), r["map"])
        r = self.d.call("no.such.cap", "x")
        self.assertTrue(r["map"]["error"].startswith("not_supported"), r["map"])
        self.assertEqual(self.d.call("backlight", "get")["rc"], 0)                   # 之後還活著

    def test_bad_scene_is_reported_like_the_remote_path(self):
        bad = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 5, "h": 5, "color": "nope"}]}
        r = self.d.call("screen", "show", hexargs(bad))
        self.assertEqual(r["rc"], 0)
        self.assertIs(r["map"]["ok"], False)
        self.assertIn("element #0", r["map"]["error"])
        self.assertEqual(r["presents"], 0)

    def test_reply_buffer_too_small_is_an_error_not_an_overflow(self):
        """snapshot 的回覆（含整張畫面）放不進 8 KB 的 out：回 -1，不寫越界，之後照常。"""
        r = self.d.call("screen", "snapshot")
        self.assertEqual(r["rc"], -1)
        self.assertEqual(self.d.call("screen", "show", hexargs(SCENE_A))["rc"], 0)

    def test_scene_gate_stash_still_validates(self):
        """要暫存的場景也先驗證：壞的回失敗、不交給 scene_stash。"""
        bad = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 5, "h": 5, "color": "nope"}]}
        self.d.ask("gate stash")
        r = self.d.call("screen", "show", hexargs(bad))        # 下一行就是 call 的回覆：沒有 stash 事件
        self.assertEqual(r["event"], "call")
        self.assertIs(r["map"]["ok"], False)
        self.assertIn("element #0", r["map"]["error"])

    def test_scene_gate_stash_on_a_local_call_keeps_the_framebuffer(self):
        before = self.d.call("screen", "show", hexargs(SCENE_A))
        self.d.ask("gate stash")
        self.d.send("call screen show " + hexargs(SCENE_B))
        stash = self.d.read()
        self.assertEqual(stash["event"], "stash")
        after = self.d.read()
        self.assertEqual(after["fb_sha"], before["fb_sha"])
        self.assertEqual(after["presents"], before["presents"])
        self.assertEqual(cbor.loads(bytes.fromhex(stash["cbor"])), SCENE_B)

    def test_on_publish_gets_the_battery_without_a_connection(self):
        events, s = self.d.sample()
        self.assertEqual(s["depth"], 0)
        got = {(e["cap"], e["data"]): cbor.loads(bytes.fromhex(e["cbor"])) for e in events}
        self.assertEqual(got[("battery", "value")], 55.0)
        self.assertEqual(got[("battery", "voltage")], 3900.0)

    def test_lock_is_balanced_and_never_nested(self):
        for _ in range(3):
            self.d.call("screen", "show", hexargs(SCENE_A))
            self.d.call("screen", "show", hexargs(SCENE_B))
            self.d.sample()
        self.d.ask("cycle")
        r = self.d.call("backlight", "get")
        self.assertGreater(r["locks"], 0)
        self.assertEqual(r["locks"], r["unlocks"])
        self.assertEqual(r["depth"], 0)
        self.assertEqual(r["nested"], 0)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


class Env:
    """Hub＋一個連著的 C 節點（3.49）＋一個查詢用的 tool client。"""

    def __init__(self, *extra, **fw):
        self.extra, self.fw = list(extra), fw
        self.tmp = tempfile.mkdtemp(prefix="edgeweave-local-", dir="/var/tmp")

    async def __aenter__(self):
        self.hub = Hub(TOKEN)
        await self.hub.start()
        self.node = FwNode("bar", self.hub.port, binary=str(build(HOST349)), extra=self.extra, **self.fw)
        self.tool = Client("tool", "cli", [], TOKEN)
        await self.node.start()
        await self.node.wait_in_pool(self.hub)
        await self.tool.connect("127.0.0.1", self.hub.port)
        await self.tool.watch_directory()
        self.nid = ids.node_id_for("bar")
        self.lines = asyncio.Queue()
        self.pump = asyncio.ensure_future(self._pump())
        return self

    async def __aexit__(self, *a):
        self.pump.cancel()
        await self.tool.close()
        await self.node.close()
        await self.hub.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def _pump(self):
        while True:
            line = await self.node.proc.stdout.readline()
            if not line:
                return
            try:
                await self.lines.put(json.loads(line))
            except ValueError:
                pass

    async def event(self, name, timeout=10.0):
        while True:
            e = await asyncio.wait_for(self.lines.get(), timeout)
            if e.get("event") == name:
                return e

    def args_file(self, args):
        p = Path(self.tmp) / "args.cbor"
        p.write_bytes(cbor.dumps(args))
        return str(p)

    async def local(self, cap, method, args=None):
        await self.node.send("local %s %s %s" % (cap, method, self.args_file(args) if args is not None else "-"))
        e = await self.event("local")
        e["map"] = cbor.loads(bytes.fromhex(e["result"])) if e.get("result") else None
        return e

    async def snap(self):
        return await self.tool.rpc(self.nid, "screen", "snapshot", {})

    async def stats(self):
        await self.node.send("stats")
        return await self.event("stats")

    def values(self, cap, data):
        return [e["value"] for e in self.hub.trace.events
                if e["ev"] == "publish" and e.get("name") == "bar" and e.get("cap") == cap and e.get("data") == data and e.get("status") == "ACCEPTED"]


class ConnectedToAHub(unittest.TestCase):
    def test_local_show_matches_remote_show(self):
        """同一份場景一次經網路 RPC、一次經 node_local_call：framebuffer 的 sha256 相同、回覆的 result map 相同。"""
        async def go():
            async with Env("--battery", "50") as e:
                remote = await e.tool.rpc(e.nid, "screen", "show", {"scene": SCENE_B})
                want = (await e.snap())["sha256"]
                self.assertTrue((await e.tool.rpc(e.nid, "screen", "show", {"scene": SCENE_A}))["ok"])
                other = (await e.snap())["sha256"]
                self.assertNotEqual(other, want)
                local = await e.local("screen", "show", {"scene": SCENE_B})
                self.assertEqual(local["rc"], 0)
                self.assertEqual(local["map"], remote)
                self.assertEqual((await e.snap())["sha256"], want)
        run(go())

    def test_a_local_show_is_not_a_hub_answer(self):
        """本機的 show 不能被當成 Hub 的 app 回覆了（會影響睡眠週期）：node.sleep 的 status 沒有 hint。"""
        async def go():
            async with Env() as e:
                await e.local("screen", "show", {"scene": SCENE_A, "next_wake_seconds": 77})
                st = await e.tool.rpc(e.nid, "sleep", "status", {})
                self.assertEqual(st, {})
        run(go())

    def test_scene_gate_stash_keeps_framebuffer(self):
        """gate 回 STASH：遠端的 show 回 ok、framebuffer 不變、scene_stash 收到的位元組就是送來的場景；本機的 show 照常畫。"""
        async def go():
            async with Env("--scene-gate", "stash") as e:
                blank = (await e.snap())["sha256"]
                r = await e.tool.rpc(e.nid, "screen", "show", {"scene": SCENE_A})
                self.assertEqual(r, {"ok": True})
                stash = await e.event("stash")
                self.assertEqual(cbor.loads(bytes.fromhex(stash["cbor"])), SCENE_A)   # Hub 送出時鍵的順序會重排，所以比內容
                self.assertEqual((await e.snap())["sha256"], blank)
                await e.local("screen", "show", {"scene": SCENE_B})                  # 本機的不被擋
                self.assertNotEqual((await e.snap())["sha256"], blank)
        run(go())

    def test_on_publish_sees_battery_and_touch(self):
        """連線中的電量與觸控發布，都經 on_publish 交出，CBOR 和送給 Hub 的相同。"""
        async def go():
            async with Env("--on-publish-events", "--battery", "50", "--battery-mv", "3800") as e:
                seen = {}
                while len([k for k in seen if k[0] == "battery"]) < 2:
                    ev = await e.event("on_publish")
                    seen[(ev["cap"], ev["data"])] = cbor.loads(bytes.fromhex(ev["cbor"]))
                self.assertEqual(seen[("battery", "value")], 50.0)
                self.assertEqual(seen[("battery", "voltage")], 3800.0)
                await e.node.send("touch tap 40 50")
                ev = await e.event("on_publish")
                while ev["cap"] != "touch":                                         # 螢幕狀態（開機點亮）等別的數據點也會經過
                    ev = await e.event("on_publish")
                self.assertEqual((ev["cap"], ev["data"]), ("touch", "event"))
                self.assertEqual(cbor.loads(bytes.fromhex(ev["cbor"])), {"kind": "tap", "x": 40, "y": 50})
                for _ in range(100):
                    if e.values("touch", "event"):
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(e.values("touch", "event"), [{"kind": "tap", "x": 40, "y": 50}])
                self.assertEqual(e.values("battery", "value"), [50.0])
        run(go())

    def test_lock_is_balanced_and_not_held_in_recv(self):
        """連線、遠端 show、觸控、本機 show 都做過之後：鎖配對、沒有巢狀、沒有任何一次在 net_recv 時持鎖。"""
        async def go():
            async with Env("--battery", "50") as e:
                await e.tool.rpc(e.nid, "screen", "show", {"scene": SCENE_A})
                await e.node.send("touch tap 40 50")
                await e.local("screen", "show", {"scene": SCENE_B})
                await e.tool.rpc(e.nid, "screen", "snapshot", {})
                await asyncio.sleep(0.3)                                             # 讓它在 net_recv 裡閒置幾圈
                s = await e.stats()
                self.assertGreater(s["locks"], 5)
                self.assertEqual(s["locks"], s["unlocks"])
                self.assertEqual(s["depth"], 0)
                self.assertEqual(s["nested"], 0)
                self.assertEqual(s["max_depth"], 1)
                self.assertEqual(s["in_recv"], 0)
        run(go())


class SourceGuards(unittest.TestCase):
    CORE = ROOT / "firmware" / "node_core"

    def test_node_core_does_not_know_the_system_layer(self):
        for p in sorted(self.CORE.glob("*")):
            text = re.sub(r"/\*.*?\*/", "", p.read_text(encoding="utf-8"), flags=re.S)
            text = "\n".join(l.split("//")[0] for l in text.splitlines())
            self.assertIsNone(re.search(r"ew_system|ew_font|ew_runtime|\blua_|\brt_[a-z]|\bwcbor", text), p.name)

    def test_the_metalio_board_takes_the_lock_only(self):
        """Metalio 這一版只接鎖：其他本機入口的 hook（on_publish、scene_gate、scene_stash）留給系統層（T7）。"""
        main = ROOT / "firmware" / "idf" / "metalio" / "main"
        lock = (main / "core_lock.c").read_text(encoding="utf-8")
        self.assertIn("xSemaphoreCreateMutex", lock)
        self.assertNotIn("Recursive", lock)                                         # node_core 不巢狀取鎖：用一般互斥鎖
        app = (main / "app_main.cpp").read_text(encoding="utf-8")
        self.assertIn("core_lock_attach(&plat)", app)
        self.assertNotIn("on_publish", app)
        self.assertNotIn("scene_gate", app)


if __name__ == "__main__":
    unittest.main()
