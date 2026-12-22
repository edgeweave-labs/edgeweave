"""A 有線待命與 B 韌體 OTA 的主機版測試（C 節點 firmware/host＋Hub 的 FirmwareManager）。

這裡驗的是 Linux 上的 C 節點與 Hub，不是真機：OTA 在主機版只寫 state-dir 的 ota.bin，
真的寫 OTA 槽、切開機分區與 bootloader 回滾要真機才算數（回報會分開寫）。
"""
import asyncio
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from hub import ids
from hub.hub import Hub
from hub.firmware import FirmwareManager
from tests.support import build
from tests.support_env import TOKEN
from tests.support_fw import EPD_BOARD, FwNode, LCD349_BOARD, fake_app_image, publish_latest


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


async def read_event(node, timeout=30.0):
    line = await asyncio.wait_for(node.proc.stdout.readline(), timeout)
    if not line:
        raise RuntimeError("C 節點結束了：%s" % (await node.proc.stderr.read()).decode()[-300:])
    return json.loads(line)


def publish(fwdir, data, version="v2", sha=None):
    return publish_latest(fwdir, data, version, sha=sha)


class OtaHost(unittest.TestCase):
    def test_ota_downloads_verifies_and_reboots(self):
        async def go():
            data = bytes((i * 7 + 3) % 256 for i in range(40000))
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                publish(Path(td) / "fw", data)
                hub = Hub(TOKEN)
                await hub.start()
                FirmwareManager(hub, Path(td) / "fw")
                node = FwNode("ota1", hub.port, deep=True, wait_ms=30000, extra=("--fw-version", "v1"))
                await node.start()
                try:
                    ev = await read_event(node)
                    self.assertEqual(ev["event"], "restart", ev)          # finish 驗過 sha256 後重開機
                    self.assertEqual((Path(node.state_dir) / "ota.bin").read_bytes(), data)
                    await hub.storage.settled()
                    st = json.loads((Path(td) / "fw" / "ota-status-ota1.json").read_text())
                    self.assertEqual(st["state"], "rebooting", st)
                    self.assertEqual(st["from"], "v1")
                    self.assertEqual(st["to"], "v2")
                    self.assertEqual(st["received"], len(data))
                    prog = [e for e in hub.trace.events if e["ev"] == "publish" and e.get("data") == "progress"]
                    self.assertTrue(prog and prog[-1]["value"] == 100, prog)
                finally:
                    await node.close()
                    await hub.stop()
        run(go())

    def test_sha_mismatch_keeps_current_firmware(self):
        async def go():
            data = b"x" * 9000
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                publish(Path(td) / "fw", data, sha=hashlib.sha256(b"other").hexdigest())
                hub = Hub(TOKEN)
                await hub.start()
                FirmwareManager(hub, Path(td) / "fw")
                node = FwNode("ota2", hub.port, deep=True, wait_ms=3000, extra=("--fw-version", "v1"))
                await node.start()
                try:
                    ev = await read_event(node)
                    self.assertEqual(ev["event"], "cycle", ev)            # 沒有重開機：照常睡回去
                    self.assertFalse((Path(node.state_dir) / "ota.bin").exists())
                    await hub.storage.settled()
                    st = json.loads((Path(td) / "fw" / "ota-status-ota2.json").read_text())
                    self.assertEqual(st["state"], "failed", st)
                    self.assertIn("sha256", st["error"])
                finally:
                    await node.close()
                    await hub.stop()
        run(go())


class WiredStandby(unittest.TestCase):
    def test_usb_present_standby_then_wake(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = FwNode("wired1", hub.port, deep=True, wait_ms=500, extra=("--usb", "--fw-version", "v1"))
            await node.start()
            try:
                ev = await read_event(node)
                self.assertEqual(ev["event"], "standby", ev)              # 有 USB：不深睡，進有線待命
                await node.send("usbwake")                               # host 送喚醒 → 再跑一輪
                ev = await read_event(node)
                self.assertEqual(ev["event"], "standby", ev)
            finally:
                await node.close()
                await hub.stop()
        run(go())

    def test_usb_glitch_does_not_sleep(self):
        # 真機教訓：host 把閒置序列埠 suspend 會讓 SOF 暫停幾十秒，板子若立刻深睡就會掉線、
        # 還得按鍵才回得來。SOF 消失後 5 分鐘內回來（usbwake）要還在待命，不能睡回去。
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = FwNode("wired2", hub.port, deep=True, wait_ms=500, extra=("--usb", "--fw-version", "v1"))
            await node.start()
            try:
                ev = await read_event(node)
                self.assertEqual(ev["event"], "standby", ev)
                await node.send("usbout")                                # SOF 消失（suspend／瞬斷）
                await node.send("usbwake")                               # 寬限期內回來 → 還在待命，再跑一輪
                ev = await read_event(node)
                self.assertEqual(ev["event"], "standby", ev)
            finally:
                await node.close()
                await hub.stop()
        run(go())


class FirmwareRestart(unittest.TestCase):
    def test_restart_reboots_node(self):
        # 遠端重開機（燒完韌體不用再按鍵）：跟 OTA finish 同一條路，先回覆再重開。
        async def go():
            from hub import ids
            from hub.firmware import _Caller
            hub = Hub(TOKEN)
            await hub.start()
            caller = _Caller(hub)
            hub.register_app(caller)
            # wait_ms 要夠長（第一輪要等它滿才會進待命；太短的話 RPC 來時節點已經睡回去不 pump）。
            # 第一輪約 wait_ms 後印 standby（read_event 上限 30 秒），usbwake 後第二輪還有約 wait_ms 的窗口。
            node = FwNode("rst1", hub.port, deep=True, wait_ms=15000, extra=("--usb", "--fw-version", "v1"))
            await node.start()
            try:
                ev = await read_event(node)
                self.assertEqual(ev["event"], "standby", ev)
                await node.send("usbwake")                                # 跑一輪（會 pump，主迴圈才收得到 RPC）
                await asyncio.sleep(3.0)
                r = await caller.call(ids.node_id_for("rst1"), "fw", "restart", {})
                self.assertTrue(r.get("ok"), r)
                ev = await read_event(node)
                self.assertEqual(ev["event"], "restart", ev)
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())


class BoardScoping(unittest.TestCase):
    """公告是一種板子一份：只有宣告同一個 board 的節點會被推。推錯板子的映像會寫進槽、開不起來（只能靠回滾）。"""

    def run_node(self, td, name, binary=None, **kw):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            FirmwareManager(hub, Path(td) / "fw")
            node = FwNode(name, hub.port, deep=True, wait_ms=3000, extra=("--fw-version", "v1"),
                          **({"binary": binary} if binary else {}))
            await node.start()
            try:
                ev = await read_event(node)
                ota = Path(node.state_dir) / "ota.bin"
                return ev, (ota.read_bytes() if ota.exists() else None)       # close() 會把節點的暫存目錄清掉，先讀
            finally:
                await node.close()
                await hub.stop()
        return run(go())

    def test_another_boards_announcement_is_not_pushed(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            publish_latest(Path(td) / "fw", fake_app_image("edgeweave_lcd349", "v2"), "v2", board=LCD349_BOARD)
            ev, written = self.run_node(td, "scope1")               # 這個節點是電子紙板
            self.assertEqual(ev["event"], "cycle", ev)              # 沒被推：照常睡回去
            self.assertIsNone(written)
            self.assertFalse((Path(td) / "fw" / "ota-status-scope1.json").exists())

    def test_matching_board_is_pushed(self):
        from tests.support import build
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            data = fake_app_image("edgeweave_lcd349", "v2", 30000)
            publish_latest(Path(td) / "fw", data, "v2", board=LCD349_BOARD)
            ev, written = self.run_node(td, "scope2", binary=build("build/fw/edgeweave-node-host-349"))
            self.assertEqual(ev["event"], "restart", ev)
            self.assertEqual(written, data)

    def test_legacy_latest_json_without_board_is_never_pushed(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fw = Path(td) / "fw"
            data = fake_app_image("edgeweave_epd154g", "v2")
            fw.mkdir(parents=True)
            (fw / "v2.bin").write_bytes(data)
            (fw / "latest.json").write_text(json.dumps({"version": "v2", "file": "v2.bin", "size": len(data),
                                                        "sha256": hashlib.sha256(data).hexdigest()}))
            ev, written = self.run_node(td, "scope3")
            self.assertEqual(ev["event"], "cycle", ev)
            self.assertIsNone(written)
            st = json.loads((fw / "ota-status-scope3.json").read_text())
            self.assertEqual(st["state"], "skipped")
            self.assertIn("board", st["error"])

    def test_announcement_whose_board_field_disagrees_with_its_file_name_is_ignored(self):
        from hub.firmware import read_latest
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            meta = publish_latest(Path(td), fake_app_image(), "v2", board=EPD_BOARD)
            (Path(td) / ("latest-%s.json" % LCD349_BOARD)).write_text(json.dumps(meta))      # epd 的內容放在 lcd349 的檔名下
            self.assertIsNone(read_latest(td, LCD349_BOARD))
            self.assertIsNotNone(read_latest(td, EPD_BOARD))


class TransportTuning(unittest.TestCase):
    def test_chunk_follows_the_peers_frame_size(self):
        from hub.firmware import CHUNK_MAX, CHUNK_MIN, FRAMES_PER_CHUNK, chunk_for
        ble = chunk_for(506)                      # ATT_MTU 512 → 每幀 payload 最多 506
        self.assertEqual(ble, 3840)               # 8 幀（＝節點收幀佇列的深度），取 256 的倍數
        self.assertEqual(FRAMES_PER_CHUNK, 8)
        self.assertEqual(chunk_for(1024), 7936)   # Wi-Fi 的節點（NODE_MY_MAX_RX）
        self.assertEqual(chunk_for(2048), CHUNK_MAX)
        self.assertEqual(chunk_for(20), CHUNK_MIN)
        self.assertEqual(chunk_for(None), CHUNK_MIN)
        self.assertEqual(chunk_for(0), CHUNK_MIN)
        for m in (17, 100, 244, 506, 1024, 4000):
            c = chunk_for(m)
            self.assertTrue(CHUNK_MIN <= c <= CHUNK_MAX and c % 256 == 0, (m, c))

    def test_hub_gives_firmware_rpcs_a_longer_timeout_than_ordinary_ones(self):
        from hub.firmware import RPC_TIMEOUT
        from hub.hub import KIND_RPC_TIMEOUT, RPC_TIMEOUT as HUB_DEFAULT
        self.assertGreater(KIND_RPC_TIMEOUT["sys.firmware"], HUB_DEFAULT)     # 第一塊要等節點抹槽
        self.assertGreaterEqual(RPC_TIMEOUT, KIND_RPC_TIMEOUT["sys.firmware"])  # 讓 Hub 先逾時，才讀得到原因

    def test_slow_firmware_rpc_survives_where_an_ordinary_one_would_time_out(self):
        from tests.fake_device.node import SysFirmware

        async def go(timeouts):
            hub = Hub(TOKEN, rpc_timeout=0.4, rpc_timeouts=timeouts)
            await hub.start()
            caller = __import__("hub.firmware", fromlist=["_Caller"])._Caller(hub)
            hub.register_app(caller)
            orig = SysFirmware.m_status

            async def slow(self, args):
                await asyncio.sleep(1.0)            # 像是第一塊要抹整個槽
                return orig(self, args)
            SysFirmware.m_status = slow
            from tests.fake_device.node import FakeDevice
            n = FakeDevice(EPD_BOARD_NAME, "slow1", TOKEN)
            await n.connect("127.0.0.1", hub.port)
            try:
                return await caller.call(n.client.node_id, "fw", "status", {}, timeout=5.0)
            finally:
                SysFirmware.m_status = orig
                await n.close()
                await hub.stop()
        ok = run(go({"sys.firmware": 5.0}))
        self.assertEqual(ok["version"], "sim-0")
        with self.assertRaises(RuntimeError) as cm:
            run(go({}))
        self.assertIn("timeout", str(cm.exception))


EPD_BOARD_NAME = EPD_BOARD


class ResumeAndRetry(unittest.TestCase):
    """FirmwareManager 對「回覆掉了」與「節點說它收到哪」的反應。用腳本化的假節點回覆，不經網路。"""

    class FakeNode:
        def __init__(self, total, lose_reply_at=None, mismatch_at=None):
            self.total, self.received, self.calls = total, 0, []
            self.lose_reply_at, self.mismatch_at = lose_reply_at, mismatch_at
            self.fired = set()

        async def call(self, node_id, cap, method, args=None, timeout=None):
            args = args or {}
            self.calls.append((method, args.get("offset")))
            if method == "status":
                return {"version": "v1", "slot": "ota_0", "pending": False}
            if method in ("begin", "abort"):
                return {"ok": True, "received": 0} if method == "begin" else {"ok": True}
            if method == "finish":
                return {"ok": self.received == self.total}
            off, data = args["offset"], args["data"]
            if off != self.received:
                return {"ok": False, "error": "bad_ota: chunk offset or length does not match progress", "received": self.received}
            self.received += len(data)
            if self.lose_reply_at == off and off not in self.fired:
                self.fired.add(off)
                raise RuntimeError("timeout: 節點在 60.0 秒內沒有回覆")      # 節點收了，回覆掉了
            return {"ok": True, "received": self.received}

    def manager(self, td, fake, data, chunk=1000, board=EPD_BOARD):
        from types import SimpleNamespace
        hub = Hub(TOKEN)
        mgr = FirmwareManager(hub, Path(td) / "fw", chunk=chunk, max_retries=3)
        mgr.caller = fake
        nid = 77
        hub.registry[nid] = SimpleNamespace(
            ep=SimpleNamespace(session=SimpleNamespace(peer_max_rx=506)), board=board,
            caps=[{"kind": "sys.firmware", "id": "fw", "methods": ["status", "begin", "chunk", "finish", "abort"]}])
        publish_latest(Path(td) / "fw", data, "v2", board=board)
        return hub, mgr, nid

    def test_lost_reply_is_resynced_from_what_the_node_actually_received(self):
        data = fake_app_image(size=5000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = self.FakeNode(len(data), lose_reply_at=2000)
            hub, mgr, nid = self.manager(td, fake, data)
            run(mgr.maybe_update(nid, "n"))
            st = json.loads((Path(td) / "fw" / "ota-status-n.json").read_text())
            self.assertEqual(st["state"], "rebooting", st)
            self.assertEqual(fake.received, len(data))
            offsets = [o for m, o in fake.calls if m == "chunk"]
            self.assertEqual(offsets.count(2000), 2)                 # 同一塊送了兩次，第二次節點說它已經有了

    def test_too_many_retries_gives_up_and_aborts(self):
        data = fake_app_image(size=5000)

        class Dead(self.FakeNode):
            async def call(self, node_id, cap, method, args=None, timeout=None):
                if method == "chunk":
                    self.calls.append((method, args["offset"]))
                    raise RuntimeError("timeout: 節點在 60.0 秒內沒有回覆")
                return await super().call(node_id, cap, method, args, timeout)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = Dead(len(data))
            hub, mgr, nid = self.manager(td, fake, data)
            run(mgr.maybe_update(nid, "n"))
            st = json.loads((Path(td) / "fw" / "ota-status-n.json").read_text())
            self.assertEqual(st["state"], "failed", st)
            self.assertEqual(len([1 for m, _ in fake.calls if m == "chunk"]), 4)    # 1 次＋重試 3 次
            self.assertIn("abort", [m for m, _ in fake.calls])                      # 放棄就叫節點丟掉半份

    def test_a_node_that_rejects_for_a_real_reason_is_not_retried(self):
        data = fake_app_image(size=3000)

        class Refuses(self.FakeNode):
            async def call(self, node_id, cap, method, args=None, timeout=None):
                if method == "chunk":
                    self.calls.append((method, args["offset"]))
                    return {"ok": False, "error": "ota_write_failed"}
                return await super().call(node_id, cap, method, args, timeout)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = Refuses(len(data))
            hub, mgr, nid = self.manager(td, fake, data)
            run(mgr.maybe_update(nid, "n"))
            st = json.loads((Path(td) / "fw" / "ota-status-n.json").read_text())
            self.assertEqual((st["state"], st["error"]), ("failed", "ota_write_failed"))
            self.assertEqual(len([1 for m, _ in fake.calls if m == "chunk"]), 1)

    def test_chunk_size_comes_from_the_connection_unless_fixed(self):
        data = fake_app_image(size=10000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = self.FakeNode(len(data))
            hub, mgr, nid = self.manager(td, fake, data, chunk=None)
            run(mgr.maybe_update(nid, "n"))
            offsets = [o for m, o in fake.calls if m == "chunk"]
            self.assertEqual(offsets[:3], [0, 3840, 7680])           # peer_max_rx=506（BLE）→ 3840 一塊


class OtaBatteryGate(unittest.TestCase):
    """PWR-3: a pushed OTA is accepted only above 30 percent battery or on USB. The device knows its battery, so the device refuses (`ota_deferred:` from sys.firmware.begin, the platform's ota_gate hook,
    the rule is ew_power_ota_allowed); the Hub treats that as "try again later", never as a failure."""

    class Gated(ResumeAndRetry.FakeNode):
        def __init__(self, total, refuse):
            super().__init__(total)
            self.refuse = refuse

        async def call(self, node_id, cap, method, args=None, timeout=None):
            if method == "begin" and self.refuse > 0:
                self.refuse -= 1
                self.calls.append(("begin", None))
                return {"ok": False, "error": "ota_deferred: battery 22%, an update needs more than 30% or USB power"}
            return await super().call(node_id, cap, method, args, timeout)

    def setup(self, td, fake, data, **kw):
        from types import SimpleNamespace
        hub = Hub(TOKEN)
        mgr = FirmwareManager(hub, Path(td) / "fw", chunk=1000, max_retries=3, poll_s=0)
        mgr.caller = fake
        nid = 77
        hub.registry[nid] = SimpleNamespace(
            ep=SimpleNamespace(session=SimpleNamespace(peer_max_rx=506)), board=EPD_BOARD, name="n", node_id=nid,
            caps=[{"kind": "sys.firmware", "id": "fw", "methods": ["status", "begin", "chunk", "finish", "abort"]}])
        publish_latest(Path(td) / "fw", data, "v2", board=EPD_BOARD, **kw)
        return hub, mgr, nid

    def status(self, td):
        return json.loads((Path(td) / "fw" / "ota-status-n.json").read_text())

    def test_a_refused_begin_is_waiting_not_failed_and_nothing_was_started(self):
        data = fake_app_image(size=3000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = self.Gated(len(data), refuse=1)
            hub, mgr, nid = self.setup(td, fake, data)
            run(mgr.maybe_update(nid, "n"))
            st = self.status(td)
            self.assertEqual(st["state"], "waiting_battery", st)
            self.assertTrue(st["error"].startswith("ota_deferred:"), st)
            self.assertEqual([m for m, _ in fake.calls], ["status", "begin"])                  # no chunk, no abort: nothing had started
            self.assertIn(nid, mgr._retry_at)                                                  # it will be asked again
            self.assertNotIn(nid, mgr.busy)
            self.assertFalse([e for e in hub.trace.events if e.get("ev") == "ota_status" and e.get("state") == "failed"])

    def test_the_next_look_after_the_battery_is_enough_pushes_it(self):
        data = fake_app_image(size=3000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = self.Gated(len(data), refuse=1)
            hub, mgr, nid = self.setup(td, fake, data)

            async def go():
                await mgr.maybe_update(nid, "n")                                               # the node came back at a sync window: refused
                self.assertEqual(self.status(td)["state"], "waiting_battery")
                self.assertEqual(mgr.check_deferred(), [])                                     # not yet: the retry time is in the future
                await mgr.maybe_update(nid, "n")                                               # the next sync window (node_up): the battery is enough now
            run(go())
            self.assertEqual(self.status(td)["state"], "rebooting")
            self.assertEqual(fake.received, len(data))

    def test_a_node_that_stays_connected_is_asked_again_after_the_retry_time(self):
        """Sync mode LIVE keeps the link, so there is no node_up to ask again at: the Hub's own timer does."""
        data = fake_app_image(size=3000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = self.Gated(len(data), refuse=1)
            hub, mgr, nid = self.setup(td, fake, data)

            async def go():
                await mgr.maybe_update(nid, "n")
                mgr._retry_at[nid] = 0.0                                                       # the time has come
                self.assertEqual(mgr.check_deferred(), ["n"])
                for _ in range(100):
                    await asyncio.sleep(0.02)
                    if self.status(td)["state"] == "rebooting":
                        break
            run(go())
            self.assertEqual(self.status(td)["state"], "rebooting")
            self.assertNotIn(nid, mgr._retry_at)

    def test_a_deferred_drill_does_not_count_as_pushed(self):
        """A drill version is pushed once per node (a bad image must not loop); a refusal that started nothing is not a push, so the drill is tried again."""
        data = fake_app_image(size=3000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = self.Gated(len(data), refuse=1)
            hub, mgr, nid = self.setup(td, fake, data)
            meta = json.loads((Path(td) / "fw" / ("latest-%s.json" % EPD_BOARD)).read_text())
            meta.update(version="drill-1", drill=True)
            (Path(td) / "fw" / ("latest-%s.json" % EPD_BOARD)).write_text(json.dumps(meta))

            async def go():
                await mgr.maybe_update(nid, "n")
                self.assertEqual(self.status(td)["state"], "waiting_battery")
                self.assertNotEqual(self.status(td)["state"], "failed")         # a refusal that started nothing blocks nothing (only a cancel, a rejection or a failed drill does)
                await mgr.maybe_update(nid, "n")
            run(go())
            self.assertEqual(self.status(td)["state"], "rebooting")

    def test_a_real_refusal_is_still_a_failure_and_aborts(self):
        data = fake_app_image(size=3000)

        class Refuses(ResumeAndRetry.FakeNode):
            async def call(self, node_id, cap, method, args=None, timeout=None):
                if method == "begin":
                    self.calls.append(("begin", None))
                    return {"ok": False, "error": "ota_begin_failed: image does not fit the inactive slot"}
                return await super().call(node_id, cap, method, args, timeout)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = Refuses(len(data))
            hub, mgr, nid = self.setup(td, fake, data)
            run(mgr.maybe_update(nid, "n"))
            self.assertEqual(self.status(td)["state"], "failed")
            self.assertIn("abort", [m for m, _ in fake.calls])
            self.assertNotIn(nid, mgr._retry_at)

    def test_the_cli_shows_waiting_for_battery_as_its_own_verdict(self):
        from cli import device
        self.assertIn("waiting_battery", device.OTA_VERDICT_TEXT)
        v = device.ota_node_view({"state": "waiting_battery", "version": "v1", "board": "b"}, [{"board": "b", "version": "v2"}])
        self.assertEqual(v["verdict"], "waiting_battery")
        v = device.ota_node_view({"state": "waiting_battery", "version": "v2", "board": "b"}, [{"board": "b", "version": "v2"}])
        self.assertEqual(v["verdict"], "up_to_date")                                           # it got there another way: nothing is waiting

    def test_the_c_node_refuses_begin_through_the_platform_gate_and_starts_nothing(self):
        """The real node_core on Linux, with a platform that says no to the first begin (--ota-gate-refuse 1)."""
        async def go():
            data = fake_app_image(size=4000)
            hub = Hub(TOKEN)
            await hub.start()
            caller = FirmwareManager(hub, Path("/var/tmp") / "ota-gate-unused", poll_s=0).caller
            node = FwNode("gate1", hub.port, wait_ms=20000, extra=("--fw-version", "v1", "--ota-gate-refuse", "1"))
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("gate1")
                args = {"version": "v2", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                r = await caller.call(nid, "fw", "begin", args)
                self.assertFalse(r["ok"], r)
                self.assertTrue(r["error"].startswith("ota_deferred: battery 12%"), r)
                r = await caller.call(nid, "fw", "chunk", {"offset": 0, "data": data[:1000]})
                self.assertFalse(r["ok"], r)                                                   # nothing was started by the refused begin
                self.assertNotIn("deferred", r.get("error", ""))
                r = await caller.call(nid, "fw", "begin", args)
                self.assertTrue(r["ok"], r)                                                    # the gate let it through the second time
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())

    def test_node_core_asks_the_gate_before_it_touches_the_slot(self):
        # (the board side of the gate, the power policy it calls, is a device product's test: it reads that product's sources)
        import re
        core = (Path(__file__).resolve().parent.parent / "deps" / "edgeweave-sdk" / "firmware" / "node_core" / "node_core.c").read_text()
        i = core.index("n->plat.ota_gate(")
        self.assertLess(i, core.index("n->plat.ota_begin(n->plat.ctx"))                       # asked before the slot is touched
        self.assertIsNone(re.search(r"battery|pct|usb", core[i - 200:i + 400].replace("ota_deferred", "").replace("why", "")), "node_core does not know batteries")


class InterruptedOta(unittest.TestCase):
    """2026-11-19 真機：OTA 中途連線被 RESET；下一輪 node_core 把 ota_active 歸零卻沒叫 ota_abort，
    平台（Molt PushUpdate）那份還開著，之後每次 begin 都被判忙碌拒絕。主機版 OTA 寫入器現在照 Molt 一樣：開著一份就拒絕再 begin。"""

    def test_a_dropped_connection_mid_update_does_not_block_the_next_begin(self):
        async def go():
            from hub import ids
            from hub.firmware import _Caller
            from link import wire
            hub = Hub(TOKEN)
            await hub.start()
            caller = _Caller(hub)
            hub.register_app(caller)
            node = FwNode("intr1", hub.port, deep=True, wait_ms=30000)
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("intr1")
                data = fake_app_image(size=4000)
                args = {"version": "v2", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                r = await caller.call(nid, "fw", "begin", args)
                self.assertTrue(r["ok"])
                r = await caller.call(nid, "fw", "chunk", {"offset": 0, "data": data[:1000]})
                self.assertEqual((r["ok"], r["received"]), (True, 1000))
                await hub.registry[nid].ep.session.reset(wire.RESET_UPSTREAM_FAILED)      # 連線在更新中途斷了
                ev = await read_event(node)
                self.assertEqual(ev["event"], "cycle", ev)                                 # 這一輪失敗收尾，沒有重開機
                await node.send("wake timer")                                              # 下一輪醒來
                for _ in range(200):
                    await asyncio.sleep(0.02)
                    if nid in hub.directory.nodes:
                        break
                r = await caller.call(nid, "fw", "begin", args)
                self.assertTrue(r["ok"], r)                                               # 舊行為：ota_begin_failed（平台說忙碌）
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())


class NoBestEffortEventsDuringOta(unittest.TestCase):
    """OTA 收韌體時節點不輪詢觸控／按鈕（見 node_core 的註解）：觸控抖動的事件不會跟 OTA 搶送出佇列，OTA 結束後才送。"""

    def test_touch_waits_until_the_update_is_over(self):
        async def go():
            from hub import ids
            from hub.firmware import _Caller
            hub = Hub(TOKEN)
            await hub.start()
            caller = _Caller(hub)
            hub.register_app(caller)
            node = FwNode("tq1", hub.port, binary=build("build/fw/edgeweave-node-host-349"))     # 有觸控的板子（3.49）
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("tq1")
                data = fake_app_image(size=4000)
                r = await caller.call(nid, "fw", "begin", {"version": "v2", "size": len(data),
                                                           "sha256": hashlib.sha256(data).hexdigest()})
                self.assertTrue(r["ok"])
                await node.touch("tap", 10, 10)
                await asyncio.sleep(0.6)                       # 節點的主迴圈每 50 ms 一圈：夠多圈了
                touches = [e for e in hub.trace.events if e["ev"] == "publish" and e.get("data") == "event"]
                self.assertEqual(touches, [], "OTA 進行中不該輪詢觸控")
                r = await caller.call(nid, "fw", "abort", {})
                self.assertTrue(r["ok"])
                for _ in range(100):
                    await asyncio.sleep(0.05)
                    touches = [e for e in hub.trace.events if e["ev"] == "publish" and e.get("data") == "event"]
                    if touches:
                        break
                self.assertEqual([t["value"]["kind"] for t in touches], ["tap"], "更新結束後事件要送出，不能丟")
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())


class FirmwareIdentity(unittest.TestCase):
    """2026-11-19：開機 log 只印 app 的 git hash（v0.1.0 與 v0.1.1 都是 da929c4），看不出跑的是哪個槽、哪一版、有沒有被回滾。
    現在開機一行＋sys.firmware.status 都帶：fw_version（發行版號）、slot、image（映像自己的版本）、pending、rejected。"""

    def test_boot_log_and_status_say_which_firmware_is_running(self):
        async def go():
            from hub import ids
            from hub.firmware import _Caller
            hub = Hub(TOKEN)
            await hub.start()
            caller = _Caller(hub)
            hub.register_app(caller)
            node = FwNode("ident1", hub.port, extra=("--fw-version", "v0.1.1"))
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("ident1")
                st = await caller.call(nid, "fw", "status", {})
                self.assertEqual(st, {"version": "v0.1.1", "slot": "host", "pending": False, "image": "host-image",
                                      "rejected": False})
                tail = await caller.call(nid, "log", "tail", {"after": -1, "epoch": 0, "lines": 40})
                boot = [l["text"] for l in tail["lines"] if l["text"].startswith("firmware:")]
                self.assertEqual(boot, ["firmware: fw_version=v0.1.1 slot=host image=host-image pending_verify=0 "
                                        "previous_update_rejected=0"])
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())

    def test_contract_and_sim_agree_on_the_status_fields(self):
        import contract
        from tests.fake_device.node import SysFirmware
        spec = contract.load()["capabilities"]["sys.firmware"]["methods"]["status"]["result"]
        self.assertEqual(set(spec), {"version", "slot", "pending", "image", "rejected"})
        sim = SysFirmware(None, "fw", "sys.firmware", None).m_status({})
        self.assertEqual(set(sim), set(spec))


class ReceivedOnMismatch(unittest.TestCase):
    def test_c_node_tells_hub_where_it_really_is_when_an_offset_is_wrong(self):
        async def go():
            from hub import ids
            from hub.firmware import _Caller
            hub = Hub(TOKEN)
            await hub.start()
            caller = _Caller(hub)
            hub.register_app(caller)
            node = FwNode("mis1", hub.port)
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("mis1")
                data = fake_app_image(size=4000)
                r = await caller.call(nid, "fw", "begin", {"version": "v2", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
                self.assertTrue(r["ok"])
                r = await caller.call(nid, "fw", "chunk", {"offset": 0, "data": data[:1000]})
                self.assertEqual((r["ok"], r["received"]), (True, 1000))
                r = await caller.call(nid, "fw", "chunk", {"offset": 500, "data": data[500:1500]})    # 重送了舊的一塊
                self.assertFalse(r["ok"])
                self.assertEqual(r["received"], 1000)                                              # 節點說它在 1000
                r = await caller.call(nid, "fw", "chunk", {"offset": r["received"], "data": data[1000:2000]})
                self.assertEqual((r["ok"], r["received"]), (True, 2000))
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())


def fake_board_packs(case, keys=(("epd154g", "waveshare-esp32-s3-epaper-1.54g"), ("lcd349", "waveshare-esp32-s3-touch-lcd-3.49"))):
    """The ESP-IDF project name of a board is read from its board pack (`idf/CMakeLists.txt`, found through the `boards` setting). The platform has no board pack:
    the tests make small ones (a board profile copied from the fixtures and a one-line CMakeLists)."""
    import plugins
    root = Path(tempfile.mkdtemp(prefix="edgeweave-packs-", dir="/var/tmp"))
    case.addCleanup(shutil.rmtree, root, True)
    fixtures = Path(__file__).resolve().parent / "fixtures" / "boards"
    packs = []
    for key, board_id in keys:
        d = root / key
        (d / "idf").mkdir(parents=True)
        shutil.copy(fixtures / (board_id + ".toml"), d / "board.toml")
        (d / "idf" / "CMakeLists.txt").write_text("project(edgeweave_%s)\n" % key, encoding="utf-8")
        packs.append(str(d))
    old = os.environ.get("EDGEWEAVE_BOARDS")
    os.environ["EDGEWEAVE_BOARDS"] = os.pathsep.join(packs)
    plugins.reset()

    def restore():
        if old is None:
            os.environ.pop("EDGEWEAVE_BOARDS", None)
        else:
            os.environ["EDGEWEAVE_BOARDS"] = old
        plugins.reset()
    case.addCleanup(restore)


class DeviceOtaCli(unittest.TestCase):
    def setUp(self):
        fake_board_packs(self)

    def test_publish_and_status(self):
        from cli import device
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            img = Path(td) / "app.bin"
            data = fake_app_image("edgeweave_epd154g", "v9", 5000)
            img.write_bytes(data)
            meta = device.ota_publish(str(img), "v9", td, "epd154g")
            self.assertEqual(meta["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(meta["board"], EPD_BOARD)
            st = device.ota_status(td)
            self.assertEqual([l["version"] for l in st["latest"]], ["v9"])
            self.assertEqual(st["latest"][0]["board"], EPD_BOARD)

    def test_publish_is_per_board_so_two_boards_do_not_overwrite_each_other(self):
        from cli import device
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            for key, project in (("epd154g", "edgeweave_epd154g"), ("lcd349", "edgeweave_lcd349")):
                img = Path(td) / (key + ".bin")
                img.write_bytes(fake_app_image(project, "v3", 5000))
                device.ota_publish(str(img), "v3", td, key)
            boards = sorted(l["board"] for l in device.ota_status(td)["latest"])
            self.assertEqual(boards, sorted([EPD_BOARD, LCD349_BOARD]))

    def test_publish_refuses_another_boards_image(self):
        # 把 lcd349 的映像公告成 epd154g：Hub 之後會推給電子紙，板子寫進去就開不起來（只能靠回滾）。
        from cli import device
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            img = Path(td) / "app.bin"
            img.write_bytes(fake_app_image("edgeweave_lcd349", "v3", 5000))
            with self.assertRaises(device.DeviceError) as cm:
                device.ota_publish(str(img), "v3", td, "epd154g")
            self.assertIn("edgeweave_lcd349", str(cm.exception))
            self.assertFalse((Path(td) / "firmware").exists() and list((Path(td) / "firmware").glob("latest-*.json")))

    def test_publish_refuses_a_file_that_is_not_an_app_image(self):
        from cli import device
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            img = Path(td) / "app.bin"
            img.write_bytes(b"\x01\x02" * 100)
            with self.assertRaises(device.DeviceError):
                device.ota_publish(str(img), "v9", td, "epd154g")

    def test_wake_magic(self):
        from cli import device
        master, slave = os.openpty()
        try:
            device.send_wake(os.ttyname(slave))
            got = os.read(master, 4096).replace(b"\r", b"")
            self.assertEqual(got, device.WAKE_MAGIC * 3)
        finally:
            os.close(master)
            os.close(slave)


class PublishReachesConnectedNodes(unittest.TestCase):
    """真機（Metalio v0.2.6）：公告 v0.2.7 後，一直醒著連著的節點永遠收不到（Hub 只在 node_up 比對）。
    現在 Hub 盯著公告檔，變了就對已連線、板子相符的節點跑同一個 maybe_update。用腳本化的假節點，不經網路。"""

    class Node(ResumeAndRetry.FakeNode):
        def __init__(self, total, version="v1"):
            super().__init__(total)
            self.version = version

        async def call(self, node_id, cap, method, args=None, timeout=None):
            if method == "status":
                self.calls.append((method, None))
                return {"version": self.version, "slot": "ota_0", "pending": False}
            return await super().call(node_id, cap, method, args, timeout)

    def setup_hub(self, td, fakes, poll_s=0, boards=None):
        """fakes：{node_id: 假節點}；boards：{node_id: 板子 id}。回傳 (hub, mgr)。"""
        from types import SimpleNamespace
        hub = Hub(TOKEN)
        mgr = FirmwareManager(hub, Path(td) / "fw", chunk=1000, max_retries=3, poll_s=poll_s)

        class Router:
            async def call(self_, node_id, cap, method, args=None, timeout=None):
                return await fakes[node_id].call(node_id, cap, method, args, timeout)
        mgr.caller = Router()
        for nid in fakes:
            hub.registry[nid] = SimpleNamespace(
                node_id=nid, name="n%d" % nid, kind="node", board=(boards or {}).get(nid, EPD_BOARD),
                ep=SimpleNamespace(session=SimpleNamespace(peer_max_rx=506)),
                caps=[{"kind": "sys.firmware", "id": "fw", "methods": ["status", "begin", "chunk", "finish", "abort"]}])
        return hub, mgr

    def methods(self, fake):
        return [m for m, _ in fake.calls]

    async def settle(self):
        """What was set going has ended (reading the image and storing the status are done in threads)."""
        await asyncio.sleep(0)
        while any(t.get_coro().__name__ == "maybe_update" for t in asyncio.all_tasks()):
            await asyncio.sleep(0.005)

    def test_a_published_version_reaches_an_already_connected_node(self):
        data = fake_app_image(size=5000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            node = self.Node(len(data))
            hub, mgr = self.setup_hub(td, {1: node})

            async def go():
                self.assertEqual(mgr.check_announcements(), [])                      # 還沒公告：什麼都不做
                publish_latest(Path(td) / "fw", data, "v2")
                self.assertEqual(mgr.check_announcements(), ["n1"])                  # 公告出現：連著的節點被排上
                await self.settle()
            run(go())
            self.assertEqual(node.received, len(data))
            self.assertIn("finish", self.methods(node))
            st = json.loads((Path(td) / "fw" / "ota-status-n1.json").read_text())
            self.assertEqual((st["state"], st["from"], st["to"], st["board"]), ("rebooting", "v1", "v2", EPD_BOARD))

    def test_an_unchanged_announcement_is_not_offered_again(self):
        data = fake_app_image(size=5000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            node = self.Node(len(data))
            hub, mgr = self.setup_hub(td, {1: node})

            async def go():
                publish_latest(Path(td) / "fw", data, "v2")
                mgr.check_announcements()
                await self.settle()
                n = len(node.calls)
                self.assertEqual(mgr.check_announcements(), [])                      # 沒變：不再排（失敗的節點不會每幾秒重試）
                await self.settle()
                self.assertEqual(len(node.calls), n)
            run(go())

    def test_a_node_that_reports_the_new_version_is_not_pushed_again(self):
        data = fake_app_image(size=5000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            node = self.Node(len(data), version="v2")                               # 已經跑公告版（例如剛重開機回來）
            hub, mgr = self.setup_hub(td, {1: node})

            async def go():
                publish_latest(Path(td) / "fw", data, "v2")
                self.assertEqual(mgr.check_announcements(), ["n1"])                  # 會問它一次 status……
                await self.settle()
                await mgr.maybe_update(1, "n1")                                      # ……之後它自己再連上來也一樣
            run(go())
            self.assertNotIn("begin", self.methods(node))
            self.assertEqual(node.received, 0)
            st = json.loads((Path(td) / "fw" / "ota-status-n1.json").read_text())
            self.assertEqual((st["state"], st["version"]), ("up_to_date", "v2"))

    def test_a_board_that_does_not_match_is_not_pushed_and_a_second_board_still_is(self):
        data = fake_app_image(size=5000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            epd, lcd = self.Node(len(data)), self.Node(len(data))
            hub, mgr = self.setup_hub(td, {1: epd, 2: lcd}, boards={2: LCD349_BOARD})

            async def go():
                publish_latest(Path(td) / "fw", data, "v2", board=EPD_BOARD)
                self.assertEqual(mgr.check_announcements(), ["n1"])                  # 只排公告那種板子的節點
                await self.settle()
            run(go())
            self.assertEqual(epd.received, len(data))
            self.assertEqual(lcd.calls, [])
            self.assertFalse((Path(td) / "fw" / "ota-status-n2.json").exists())

    def test_a_node_that_is_already_updating_is_left_alone(self):
        data = fake_app_image(size=5000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            node = self.Node(len(data))
            hub, mgr = self.setup_hub(td, {1: node})
            mgr.busy.add(1)                                                         # 正在被推（同一條 busy 規則）

            async def go():
                publish_latest(Path(td) / "fw", data, "v2")
                mgr.check_announcements()
                await self.settle()
            run(go())
            self.assertEqual(node.calls, [])

    def test_a_disconnected_node_and_a_node_without_ota_methods_are_skipped(self):
        data = fake_app_image(size=5000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            gone, sim = self.Node(len(data)), self.Node(len(data))
            hub, mgr = self.setup_hub(td, {1: gone, 2: sim})
            hub.registry[1].ep = None                                               # 離線（等它下次連上，node_up 會比對）
            hub.registry[2].caps[0]["methods"] = ["status"]                         # 假裝置只有 status

            async def go():
                publish_latest(Path(td) / "fw", data, "v2")
                self.assertEqual(mgr.check_announcements(), ["n2"])
                await self.settle()
            run(go())
            self.assertEqual(gone.calls, [])
            self.assertNotIn("begin", self.methods(sim))

    def test_the_hub_watches_the_files_by_itself_and_stops_with_the_hub(self):
        data = fake_app_image(size=5000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            node = self.Node(len(data))

            async def go():
                hub, mgr = self.setup_hub(td, {1: node}, poll_s=0.02)
                publish_latest(Path(td) / "fw", data, "v1")                           # 啟動後才公告的第一份（node 在跑 v1 → 不推）
                publish_latest(Path(td) / "fw", data, "v2")
                for _ in range(100):
                    await asyncio.sleep(0.02)
                    if node.received == len(data):
                        break
                self.assertEqual(node.received, len(data))
                hub.registry.clear()                                                  # 假節點沒有真的連線可關
                await hub.stop()
                await asyncio.sleep(0.05)
                self.assertTrue(mgr._watch.done())
            run(go())

    def test_an_announcement_that_exists_at_startup_is_the_baseline(self):
        data = fake_app_image(size=5000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            publish_latest(Path(td) / "fw", data, "v2")
            node = self.Node(len(data))
            hub, mgr = self.setup_hub(td, {1: node})

            async def go():
                self.assertEqual(mgr.check_announcements(), [])                      # 開機時就在的公告：node_up 各自比對過，不重推
                await self.settle()
            run(go())
            self.assertEqual(node.calls, [])

    def test_a_half_written_announcement_is_ignored_until_it_is_complete(self):
        from hub.firmware import announcements
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fw = Path(td)
            (fw / ("latest-%s.json" % EPD_BOARD)).write_text('{"board": "x", "vers')
            self.assertEqual(announcements(fw), {})
            publish_latest(fw, fake_app_image(), "v2")
            self.assertEqual(list(announcements(fw)), [EPD_BOARD])

    def test_publish_replaces_the_announcement_in_one_step(self):
        from hub.molt_release import write_latest
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            write_latest(td, "v2", fake_app_image(), EPD_BOARD)
            self.assertEqual([p.name for p in Path(td).glob("*.tmp")], [])


class OtaStatusTellsTheTruth(unittest.TestCase):
    """`weave device ota status` 比對「節點跑的版本」與「現在公告的版本」，不照抄 Hub 上次比對當下寫的 up_to_date。"""

    def status_for(self, node, latest_version="v0.2.7", drill=False):
        from cli import device
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            meta = publish_latest(Path(td) / "firmware", fake_app_image(), latest_version, board=EPD_BOARD)
            if drill:
                meta["drill"] = True
                (Path(td) / "firmware" / ("latest-%s.json" % EPD_BOARD)).write_text(json.dumps(meta))
            (Path(td) / "firmware" / "ota-status-n.json").write_text(json.dumps(dict({"node": "n", "board": EPD_BOARD}, **node)))
            return device.ota_status(td)["nodes"][0]

    def test_a_stale_up_to_date_does_not_hide_a_newer_announcement(self):
        n = self.status_for({"state": "up_to_date", "version": "v0.2.6"})
        self.assertEqual((n["running"], n["published"], n["verdict"]), ("v0.2.6", "v0.2.7", "update_pending"))

    def test_up_to_date_only_when_the_versions_match(self):
        n = self.status_for({"state": "up_to_date", "version": "v0.2.7"})
        self.assertEqual(n["verdict"], "up_to_date")
        n = self.status_for({"state": "rebooting", "from": "v0.2.6", "to": "v0.2.7"}, latest_version="v0.2.7")
        self.assertEqual(n["verdict"], "rebooting")

    def test_a_node_that_is_newer_or_on_a_dev_build_is_reported_as_different_not_up_to_date(self):
        self.assertEqual(self.status_for({"state": "up_to_date", "version": "v0.2.9"})["verdict"], "differs")
        self.assertEqual(self.status_for({"state": "up_to_date", "version": "git-ab12cd3"})["verdict"], "differs")

    def test_a_failed_push_stays_failed_and_a_status_without_a_board_still_compares_when_there_is_one_announcement(self):
        n = self.status_for({"state": "failed", "error": "boom", "from": "v0.2.6", "to": "v0.2.7"})
        self.assertEqual(n["verdict"], "failed")
        from cli import device
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            publish_latest(Path(td) / "firmware", fake_app_image(), "v0.2.7")
            (Path(td) / "firmware" / "ota-status-old.json").write_text(json.dumps({"node": "old", "state": "up_to_date", "version": "v0.2.6"}))
            self.assertEqual(device.ota_status(td)["nodes"][0]["verdict"], "update_pending")

    def test_the_cli_line_names_both_versions(self):
        from cli import device
        n = self.status_for({"state": "up_to_date", "version": "v0.2.6"})
        self.assertIn("update_pending", device.OTA_VERDICT_TEXT)
        self.assertNotEqual(device.OTA_VERDICT_TEXT[n["verdict"]], device.OTA_VERDICT_TEXT["up_to_date"])


if __name__ == "__main__":
    unittest.main()
