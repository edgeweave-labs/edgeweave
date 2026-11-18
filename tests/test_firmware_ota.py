"""A 有線待命與 B 韌體 OTA 的主機版測試（C 節點 firmware/host＋Hub 的 FirmwareManager）。

這裡驗的是 Linux 上的 C 節點與 Hub，不是真機：OTA 在主機版只寫 state-dir 的 ota.bin，
真的寫 OTA 槽、切開機分區與 bootloader 回滾要真機才算數（回報會分開寫）。
"""
import asyncio
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from hub.hub import Hub
from hub.firmware import FirmwareManager
from tests.support_aiq import TOKEN
from tests.support_fw import FwNode


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


async def read_event(node, timeout=30.0):
    line = await asyncio.wait_for(node.proc.stdout.readline(), timeout)
    if not line:
        raise RuntimeError("C 節點結束了：%s" % (await node.proc.stderr.read()).decode()[-300:])
    return json.loads(line)


def publish(fwdir, data, version="v2", sha=None):
    fwdir = Path(fwdir)
    fwdir.mkdir(parents=True, exist_ok=True)
    (fwdir / ("%s.bin" % version)).write_bytes(data)
    meta = {"version": version, "file": "%s.bin" % version, "size": len(data),
            "sha256": sha or hashlib.sha256(data).hexdigest()}
    (fwdir / "latest.json").write_text(json.dumps(meta))
    return meta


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


class DeviceOtaCli(unittest.TestCase):
    def test_publish_and_status(self):
        from cli import device
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            img = Path(td) / "app.bin"
            img.write_bytes(b"\x01\x02" * 100)
            meta = device.ota_publish(str(img), "v9", td)
            self.assertEqual(meta["sha256"], hashlib.sha256(b"\x01\x02" * 100).hexdigest())
            st = device.ota_status(td)
            self.assertEqual(st["latest"]["version"], "v9")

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


if __name__ == "__main__":
    unittest.main()
