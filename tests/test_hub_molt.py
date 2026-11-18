"""Hub 推送前的版本閘門：只有 release 明確比較新才推（Molt 同規則）。

和 tests/test_firmware_ota.py 分開：那邊是傳輸層（停擺中工作）；這裡只驗版本判斷的接線。
"""
import asyncio
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from hub.hub import Hub
from hub.firmware import FirmwareManager
from tests.support_aiq import TOKEN
from tests.support_fw import FwNode


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


async def wait_ota_status(hub, name, timeout=25.0):
    """等 FirmwareManager 寫下這台的 ota_status（抛錨時不靠節點自己的事件）。"""
    import time
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        evs = hub.trace.find("ota_status", node=name)
        if evs:
            return evs[-1]
        await asyncio.sleep(0.5)
    raise TimeoutError("等不到 %s 的 ota_status" % name)


def publish(fwdir, data, version):
    fwdir = Path(fwdir)
    fwdir.mkdir(parents=True, exist_ok=True)
    (fwdir / ("%s.bin" % version)).write_bytes(data)
    meta = {"version": version, "file": "%s.bin" % version, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}
    (fwdir / "latest.json").write_text(json.dumps(meta))
    return meta


def status_of(td):
    return json.loads((Path(td) / "fw" / "ota-status-ota9.json").read_text())


class VersionGateTests(unittest.TestCase):
    def check_skips_push(self, running, latest):
        async def go():
            data = bytes((i * 7 + 3) % 256 for i in range(40000))
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                publish(Path(td) / "fw", data, latest)
                hub = Hub(TOKEN)
                await hub.start()
                FirmwareManager(hub, Path(td) / "fw")
                node = FwNode("ota9", hub.port, deep=True, wait_ms=30000,
                              extra=("--fw-version", running))
                await node.start()
                try:
                    await wait_ota_status(hub, "ota9")           # Hub 有判斷且記錄
                    st = status_of(td)
                    self.assertEqual(st["state"], "up_to_date", st)
                    self.assertEqual(st["version"], running)
                    self.assertFalse((Path(node.state_dir) / "ota.bin").exists())  # 沒有寫槽
                finally:
                    await node.close()
                    await hub.stop()
        run(go())

    def test_same_version_skips_push(self):
        self.check_skips_push("v1.2.0", "v1.2.0")

    def test_newer_device_skips_push(self):
        self.check_skips_push("v1.2.1", "v1.2.0")                # 不降版

    def test_dev_version_skips_push(self):
        self.check_skips_push("git-97342cc", "v1.2.0")           # 開發版不推

    # 註：亂圖拒收只能在真機驗（host 節點不判映像頭，只管傳輸＋sha；真機 drill 已證安全）。
    # Molt lib 本體的判斷由上游 tests/host/run.sh 覆蓋。


if __name__ == "__main__":
    unittest.main()
