"""sys.log（遠端 log）：契約、假裝置、C 節點（Linux 平台層）、CLI 游標。

環形緩衝本身（Molt 的 logring.c）的行為在 tests/test_logring.py。這裡驗接線：
Hub 的契約檢查、節點回覆的形狀、序號／epoch／dropped／reset 經 RPC 走得通、CLI 的游標邏輯。
真機（ESP_LOG 掛勾、深睡清空、BLE 上讀）不在這裡；C 節點不是真機。
"""
import asyncio
import tempfile
import unittest
from pathlib import Path

import contract
from cli.device import LOG_MAX_LINES, LogCursor, read_log
from hub import ids
from hub.client import Client, RpcError
from hub.firmware import _Caller
from hub.hub import Hub
from tests.fake_device.node import FakeDevice
from tests.support_env import TOKEN
from tests.support_async import TOKEN as ATOKEN, asynctest
from tests.support_fw import FwNode

EPAPER = "waveshare-esp32-s3-epaper-1.54g"
LCD349 = "waveshare-esp32-s3-touch-lcd-3.49"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


async def tool(env):
    c = Client("tool", "tool", [], ATOKEN)
    await c.connect("127.0.0.1", env.hub.port)
    env.clients.append(c)
    await c.watch_directory()
    return c


class Contract(unittest.TestCase):
    def test_sys_log_is_a_read_permission_capability_with_a_tail_method(self):
        c = contract.load()
        d = c["capabilities"]["sys.log"]
        self.assertEqual(d["permission"], "read")           # 只讀：不需要「控制輸出」的權限
        self.assertEqual(list(d["methods"]), ["tail"])
        self.assertEqual(set(d["methods"]["tail"]["args"]), {"after", "epoch", "lines"})
        self.assertEqual(set(d["methods"]["tail"]["result"]), {"lines", "epoch", "next", "dropped", "more", "reset"})

    def test_both_real_boards_declare_it(self):
        from plugins.library import load_board
        for b in (EPAPER, LCD349):
            self.assertIn("sys.log", [x["kind"] for x in load_board(b)["capability"]], b)

    def test_tail_args_and_result_are_checked_by_the_hub(self):
        ck = contract.checker()
        c = contract.load()["capabilities"]["sys.log"]["methods"]["tail"]
        ck.fields(c["args"], {"after": -1, "epoch": 0, "lines": 10}, "args")
        with self.assertRaises(ValueError):
            ck.fields(c["args"], {"after": "x", "epoch": 0, "lines": 10}, "args")
        ck.fields(c["result"], {"lines": [{"seq": 1, "text": "a"}], "epoch": 5, "next": 1, "dropped": 0, "more": False,
                                "reset": False}, "result")


class SimLog(unittest.TestCase):
    @asynctest
    async def test_sim_node_tail_follows_sequence_numbers(self, env):
        n = FakeDevice(EPAPER, "e", ATOKEN)
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        t = await tool(env)
        nid = n.client.node_id
        r = await t.rpc(nid, "log", "tail", {"after": -1, "epoch": 0, "lines": 5})
        self.assertTrue(r["lines"][-1]["text"].startswith("connected to hub"))
        for i in range(3):
            n.log("event %d" % i)
        r2 = await t.rpc(nid, "log", "tail", {"after": r["next"], "epoch": r["epoch"], "lines": 40})
        self.assertEqual([l["text"] for l in r2["lines"]], ["event 0", "event 1", "event 2"])
        self.assertEqual(r2["lines"][0]["seq"], r["next"] + 1)
        r3 = await t.rpc(nid, "log", "tail", {"after": r2["next"], "epoch": r2["epoch"], "lines": 40})
        self.assertEqual((r3["lines"], r3["next"], r3["dropped"], r3["reset"]), ([], r2["next"], 0, False))

    @asynctest
    async def test_a_different_epoch_means_the_node_rebooted(self, env):
        n = FakeDevice(EPAPER, "e", ATOKEN)
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        t = await tool(env)
        r = await t.rpc(n.client.node_id, "log", "tail", {"after": -1, "epoch": 0, "lines": 5})
        again = await t.rpc(n.client.node_id, "log", "tail", {"after": r["next"], "epoch": r["epoch"] + 1, "lines": 5})
        self.assertTrue(again["reset"])
        self.assertEqual(again["lines"][0]["seq"], 1)


class HostNodeLog(unittest.TestCase):
    def test_c_node_serves_its_own_log_through_the_hub(self):
        # C 節點（Linux 平台層）的 log 回呼同時寫進 Molt 的環形緩衝；OTA begin 會讓 node_core 記一行。
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            caller = _Caller(hub)
            hub.register_app(caller)
            node = FwNode("log1", hub.port)
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("log1")
                first = await caller.call(nid, "log", "tail", {"after": -1, "epoch": 0, "lines": 40})
                self.assertNotEqual(first["epoch"], 0)
                sha = "0" * 64
                r = await caller.call(nid, "fw", "begin", {"version": "v2", "size": 1234, "sha256": sha})
                self.assertTrue(r["ok"], r)
                await caller.call(nid, "fw", "abort", {})
                got = await caller.call(nid, "log", "tail", {"after": first["next"], "epoch": first["epoch"], "lines": 40})
                self.assertTrue(any("ota: begin 1234 bytes" in l["text"] for l in got["lines"]), got)
                seqs = [l["seq"] for l in got["lines"]]
                self.assertEqual(seqs, list(range(first["next"] + 1, first["next"] + 1 + len(seqs))))
                self.assertFalse(got["reset"])
                self.assertEqual(got["epoch"], first["epoch"])
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())

    def test_c_node_reports_dropped_when_the_reader_is_too_slow(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            caller = _Caller(hub)
            hub.register_app(caller)
            node = FwNode("log2", hub.port)
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("log2")
                sha = "0" * 64
                for _ in range(450):                            # 每次 begin 記一行；緩衝 8 KB 放不下這麼多
                    await caller.call(nid, "fw", "begin", {"version": "v2", "size": 1000, "sha256": sha})
                got = await caller.call(nid, "log", "tail", {"after": 0, "epoch": 0, "lines": 40})
                self.assertGreater(got["dropped"], 0)
                self.assertEqual(got["lines"][0]["seq"], got["dropped"] + 1)
                self.assertTrue(got["more"])
                self.assertLessEqual(len(got["lines"]), LOG_MAX_LINES)
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())

    def test_lines_clamped_and_reply_fits(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            caller = _Caller(hub)
            hub.register_app(caller)
            node = FwNode("log3", hub.port)
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("log3")
                for _ in range(60):
                    await caller.call(nid, "fw", "begin", {"version": "v2", "size": 1000, "sha256": "0" * 64})
                got = await caller.call(nid, "log", "tail", {"after": -1, "epoch": 0, "lines": 100000})
                self.assertEqual(len(got["lines"]), LOG_MAX_LINES)
                got = await caller.call(nid, "log", "tail", {"after": -1, "epoch": 0, "lines": 0})
                self.assertEqual(len(got["lines"]), 1)
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())


class Cursor(unittest.TestCase):
    def reply(self, lines, nxt, epoch=7, dropped=0, more=False, reset=False):
        return {"lines": [{"seq": s, "text": t} for s, t in lines], "next": nxt, "epoch": epoch, "dropped": dropped,
                "more": more, "reset": reset}

    def test_first_ask_is_the_tail_then_follows_after_next(self):
        c = LogCursor(tail=10)
        self.assertEqual(c.args(), {"after": -1, "epoch": 0, "lines": 10})
        out, notes, more = c.feed(self.reply([(5, "a"), (6, "b")], 6))
        self.assertEqual((out, notes, more), (["a", "b"], [], False))
        self.assertEqual(c.args(), {"after": 6, "epoch": 7, "lines": LOG_MAX_LINES})

    def test_from_start_asks_after_zero(self):
        self.assertEqual(LogCursor(from_start=True).args()["after"], 0)

    def test_tail_is_clamped_to_the_node_limit(self):
        self.assertEqual(LogCursor(tail=9999).args()["lines"], LOG_MAX_LINES)
        self.assertEqual(LogCursor(tail=0).args()["lines"], 1)

    def test_dropped_and_reboot_are_announced_not_hidden(self):
        c = LogCursor()
        c.feed(self.reply([(1, "x")], 1))
        _out, notes, _ = c.feed(self.reply([(9, "y")], 9, dropped=7))
        self.assertTrue(any("7" in n for n in notes), notes)
        _out, notes, _ = c.feed(self.reply([(1, "z")], 1, epoch=99, reset=True))
        self.assertTrue(any("重開機" in n for n in notes), notes)
        self.assertEqual(c.args()["epoch"], 99)

    def test_first_reply_with_reset_does_not_claim_a_reboot(self):
        c = LogCursor(from_start=True)
        _out, notes, _ = c.feed(self.reply([(1, "x")], 1, reset=True))
        self.assertEqual(notes, [])


class ReadLogViaHub(unittest.TestCase):
    def test_read_log_prints_lines_and_stops_without_follow(self):
        # 端到端：hub.json 連線檔 → tool client → RPC → 印出。用假裝置，不碰序列埠。
        from cli import hubfile

        async def go():
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                hub = Hub(TOKEN)
                await hub.start()
                n = FakeDevice(EPAPER, "logsim", TOKEN)
                await n.connect("127.0.0.1", hub.port)
                n.log("hello from the node")
                hf = Path(td) / "hub.json"
                import os
                hubfile.write({"pid": os.getpid(), "host": "127.0.0.1", "port": hub.port, "token": TOKEN}, hf)
                out, notes = [], []
                try:
                    printed = await read_log(hf, "logsim", False, 10, False, 0.1, out.append, notes.append)
                    self.assertGreaterEqual(printed, 2)
                    self.assertIn("hello from the node", out)
                    from cli.device import DeviceError
                    with self.assertRaises(DeviceError) as cm:
                        await read_log(hf, "no-such-node", False, 10, False, 0.1, out.append, notes.append)
                    self.assertIn("no-such-node", str(cm.exception))
                finally:
                    await n.close()
                    await hub.stop()
        run(go())

    def test_a_node_without_sys_log_is_explained(self):
        from cli import hubfile
        from cli.device import DeviceError

        async def go():
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                hub = Hub(TOKEN)
                await hub.start()
                n = FakeDevice("waveshare-esp32-c6-touch-lcd-1.83", "old", TOKEN)     # 這塊板子沒宣告 sys.log
                await n.connect("127.0.0.1", hub.port)
                hf = Path(td) / "hub.json"
                import os
                hubfile.write({"pid": os.getpid(), "host": "127.0.0.1", "port": hub.port, "token": TOKEN}, hf)
                try:
                    with self.assertRaises(DeviceError) as cm:
                        await read_log(hf, "old", False, 10, False, 0.1, lambda t: None, lambda t: None)
                    self.assertIn("沒有 sys.log", str(cm.exception))
                finally:
                    await n.close()
                    await hub.stop()
        run(go())


class ReadFirmwareIdentityViaHub(unittest.TestCase):
    """weave device fw：經 Hub 問節點現在跑的槽、版號、映像版本、待確認、回滾痕跡（端到端，假裝置，不碰序列埠）。"""

    def test_prints_the_five_facts_and_explains_a_missing_node(self):
        from cli import hubfile
        from cli.device import DeviceError, format_firmware_identity, read_firmware_identity

        async def go():
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                hub = Hub(TOKEN)
                await hub.start()
                n = FakeDevice(EPAPER, "fwsim", TOKEN)
                await n.connect("127.0.0.1", hub.port)
                hf = Path(td) / "hub.json"
                import os
                hubfile.write({"pid": os.getpid(), "host": "127.0.0.1", "port": hub.port, "token": TOKEN}, hf)
                try:
                    r = await read_firmware_identity(hf, "fwsim")
                    text = format_firmware_identity(r)
                    for want in ("fwsim", "執行中的槽：sim", "version：sim-0", "image：sim-image", "待確認 pending：否", "回滾過 rejected：否"):
                        self.assertIn(want, text)
                    with self.assertRaises(DeviceError) as cm:
                        await read_firmware_identity(hf, "no-such-node")
                    self.assertIn("no-such-node", str(cm.exception))
                finally:
                    await n.close()
                    await hub.stop()
        run(go())

    def test_a_rolled_back_node_is_called_out(self):
        from cli.device import format_firmware_identity
        text = format_firmware_identity({"node": "n", "boot_id": "b", "slot": "ota_0", "version": "v0.1.1", "image": "da929c4",
                                         "pending": True, "rejected": True})
        self.assertIn("待確認 pending：是", text)
        self.assertIn("回滾過 rejected：是", text)


class ReadLogWait(unittest.TestCase):
    """--wait：節點一輪一輪連線，不在能力池時等它出現，先 hold 再讀，結束放開（只走 Hub，不碰序列埠）。"""

    def harness(self, body, board=EPAPER, no_sleep=False):
        from cli import hubfile

        async def go():
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                hub = Hub(TOKEN)
                await hub.start()
                n = FakeDevice(board, "waitsim", TOKEN)
                if no_sleep:
                    n.caps = [c for c in n.caps if c["kind"] != "node.sleep"]
                events = []
                tail = n.providers[next(c["id"] for c in n.caps if c["kind"] == "sys.log")]
                orig_tail = tail.m_tail
                tail.m_tail = lambda args: (events.append("tail"), orig_tail(args))[1]
                if not no_sleep:
                    sl = n.sleep_provider()
                    orig_hold = sl.m_hold
                    sl.m_hold = lambda args: (events.append("hold%d" % args["seconds"]), orig_hold(args))[1]
                hf = Path(td) / "hub.json"
                import os
                hubfile.write({"pid": os.getpid(), "host": "127.0.0.1", "port": hub.port, "token": TOKEN}, hf)
                try:
                    await body(n, hub, hf, events)
                finally:
                    await n.close()
                    await hub.stop()
        run(go())

    def test_waits_for_the_node_holds_first_reads_then_releases(self):
        async def body(n, hub, hf, events):
            out, notes = [], []
            task = asyncio.ensure_future(read_log(hf, "waitsim", False, 10, False, 0.1, out.append, notes.append, wait_s=5))
            await asyncio.sleep(0.4)
            self.assertFalse(task.done())               # 節點還沒出現：沒有報 offline，在等
            self.assertEqual(events, [])
            n.log("woke up once")
            await n.connect("127.0.0.1", hub.port)      # 節點這一輪醒來了
            printed = await asyncio.wait_for(task, 10)
            self.assertGreaterEqual(printed, 1)
            self.assertIn("woke up once", out)
            self.assertEqual(events[0], "hold60")       # 先 hold、才讀
            self.assertEqual(events[1], "tail")
            self.assertEqual(events[-1], "hold1")       # 結束時放開
            self.assertLessEqual(n.hold_until - n.clock(), 1.01)
        self.harness(body)

    def test_old_behaviour_without_wait_still_fails_fast_as_offline(self):
        from cli.device import DeviceError

        async def body(n, hub, hf, events):
            with self.assertRaises(DeviceError) as cm:
                await read_log(hf, "waitsim", False, 10, False, 0.1, lambda t: None, lambda t: None)
            self.assertIn("offline", str(cm.exception))
            self.assertEqual(events, [])
        self.harness(body)

    def test_gives_up_after_the_wait_with_a_clear_message(self):
        from cli.device import DeviceError

        async def body(n, hub, hf, events):
            with self.assertRaises(DeviceError) as cm:
                await read_log(hf, "waitsim", False, 10, False, 0.1, lambda t: None, lambda t: None, wait_s=0.5)
            self.assertIn("等了", str(cm.exception))
            self.assertIn("waitsim", str(cm.exception))
        self.harness(body)

    def test_node_without_node_sleep_is_only_waited_for(self):
        async def body(n, hub, hf, events):
            out = []
            task = asyncio.ensure_future(read_log(hf, "waitsim", False, 10, False, 0.1, out.append, lambda t: None, wait_s=5))
            await asyncio.sleep(0.3)
            n.log("no sleep cap")
            await n.connect("127.0.0.1", hub.port)
            await asyncio.wait_for(task, 10)
            self.assertIn("no sleep cap", out)
            self.assertEqual(events, ["tail"])          # 沒有 hold 也沒有 release
        self.harness(body, no_sleep=True)

    def test_follow_keeps_holding_and_releases_at_the_end(self):
        async def body(n, hub, hf, events):
            out = []
            n.log("first")
            await n.connect("127.0.0.1", hub.port)
            task = asyncio.ensure_future(read_log(hf, "waitsim", True, 10, False, 0.05, out.append, lambda t: None,
                                                  wait_s=5, hold_refresh_s=0.2))
            await asyncio.sleep(1.0)
            self.assertGreaterEqual(events.count("hold60"), 3)      # 持續 hold（0.2 秒一次）
            task.cancel()                                           # 等於 Ctrl-C
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(events[-1], "hold1")                   # 結束時放開
        self.harness(body)

    def test_follow_holds_again_when_the_node_comes_back_as_a_new_boot(self):
        async def body(n, hub, hf, events):
            out = []
            await n.connect("127.0.0.1", hub.port)
            task = asyncio.ensure_future(read_log(hf, "waitsim", True, 10, False, 0.05, out.append, lambda t: None,
                                                  wait_s=5, hold_refresh_s=60))
            await asyncio.sleep(0.5)
            self.assertEqual(events.count("hold60"), 1)             # 還沒到更新時間：不重複 hold
            await n.client.close()                                  # 節點睡著了
            await asyncio.sleep(0.3)
            await n.connect("127.0.0.1", hub.port)                  # 下一輪：新的 boot_id
            await asyncio.sleep(0.8)
            self.assertEqual(events.count("hold60"), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.harness(body)


if __name__ == "__main__":
    unittest.main()
