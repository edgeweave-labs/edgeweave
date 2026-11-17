"""weave device：設定檔、計畫、拒絕條件。這裡不跑 ESP-IDF 建置（太慢，用 `weave device build`）、也不碰任何序列埠。"""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cli import device
from cli import main as cli_main
from tests.support import ROOT


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="edgeweave-dev-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def env_file(self, text, mode=0o600):
        p = self.dir / "edgeweave.env"
        p.write_text(text)
        os.chmod(p, mode)
        return p


GOOD = ("EDGEWEAVE_WIFI_SSID=my \"net\"\nEDGEWEAVE_WIFI_PASSWORD=pass\\word?1\nEDGEWEAVE_HUB_HOST=192.0.2.20\n"
        "EDGEWEAVE_HUB_PORT=7788\nEDGEWEAVE_NODE_NAME=epaper-1\nEDGEWEAVE_NODE_KEY=" + "ab" * 32 + "\n")


class Values(Tmp):
    def test_good_file_becomes_a_header_with_escaped_strings(self):
        v = device.load_values(False, self.env_file(GOOD))
        h = device.config_header(v)
        self.assertIn('#define EW_WIFI_SSID "my \\042net\\042"', h)           # 引號、反斜線、問號（避免三字母組）都跳脫
        self.assertIn('#define EW_WIFI_PASSWORD "pass\\134word\\0771"', h)
        self.assertIn("#define EW_HUB_PORT 7788", h)
        self.assertIn("0xab,0xab", h)

    def test_missing_world_readable_zero_key_and_short_key_are_refused_with_a_clear_reason(self):
        with self.assertRaises(device.DeviceError) as cm:
            device.load_values(False, self.dir / "nope.env")
        self.assertIn("edgeweave.env.example", str(cm.exception))
        with self.assertRaises(device.DeviceError) as cm:
            device.load_values(False, self.env_file(GOOD, 0o644))
        self.assertIn("chmod 600", str(cm.exception))
        with self.assertRaises(device.DeviceError) as cm:
            device.load_values(False, self.env_file(GOOD.replace("ab" * 32, "00" * 32)))
        self.assertIn("全 0", str(cm.exception))
        with self.assertRaises(device.DeviceError):
            device.load_values(False, self.env_file(GOOD.replace("ab" * 32, "abcd")))
        with self.assertRaises(device.DeviceError) as cm:
            device.load_values(False, self.env_file(GOOD.replace("EDGEWEAVE_HUB_PORT=7788\n", "")))
        self.assertIn("EDGEWEAVE_HUB_PORT", str(cm.exception))
        self.assertNotIn("abab", str(cm.exception))                              # 錯誤訊息不帶值

    def test_the_test_values_file_is_fake_and_loads(self):
        v = device.load_values(True)
        self.assertEqual(v["env"]["EDGEWEAVE_HUB_HOST"], "192.0.2.10")           # 文件保留的測試位址
        self.assertIn("test", v["env"]["EDGEWEAVE_WIFI_SSID"])

    def test_example_file_has_every_required_field(self):
        text = (device.ROOT / "config" / "edgeweave.env.example").read_text()
        for k in device.REQUIRED_FIELDS:
            self.assertIn(k + "=", text)

    def test_nothing_secret_is_committed_in_firmware_or_examples(self):
        """repo 裡（firmware、config）不得出現看起來像真金鑰的 64 個 16 進位字元（範例用全 0、測試用全 1）。"""
        import re
        for p in list((device.ROOT / "firmware").rglob("*")) + list((device.ROOT / "config").glob("*")):
            if p.is_file() and p.suffix in (".c", ".h", ".cpp", ".txt", ".csv", ".defaults", ".env", ".example", ".md", ".py"):
                for m in re.findall(r"EDGEWEAVE_NODE_KEY=([0-9a-fA-F]{64})", p.read_text(errors="replace")):
                    self.assertIn(m, ("0" * 64, "1" * 64), str(p))


class Plans(Tmp):
    def verified_backup(self):
        a = self.dir / "epd154g-x-a.bin"
        data = bytearray(b"\xff" * 0x800000)
        data[0x8000:0x8002] = b"\xaa\x50"
        a.write_bytes(bytes(data))
        b = self.dir / "epd154g-x-b.bin"
        b.write_bytes(bytes(data))
        meta = device.finish_backup(a, b, 0x800000)
        return a, meta

    def test_backup_plan_reads_twice_then_reboots_without_buttons(self):
        steps, first = device.backup_plan("epd154g", "/dev/ttyACM0", self.dir)
        cmds = [c for _, c in steps if c]
        self.assertEqual([c[c.index("--after") + 2] for c in cmds], ["chip_id", "flash_id", "read_flash", "read_flash", "chip_id"])
        for c in cmds[:-1]:
            self.assertEqual(c[c.index("--after") + 1], "no_reset")               # 中間步驟不斷電
            self.assertEqual(c[:3], ["python", "-m", "esptool"])
            self.assertNotIn("write_flash", c)                                      # 備份只讀
            self.assertNotIn("erase_flash", c)
        self.assertEqual(cmds[-1][cmds[-1].index("--after") + 1], "hard_reset")   # 最後重開機回 app（已驗不斷電）

    def test_finish_backup_checks_size_identity_and_partition_table(self):
        a, meta = self.verified_backup()
        self.assertTrue(meta["verified"])
        self.assertEqual(device.verify_backup_manifest(a)["sha256"], device.sha256_file(a))
        a.write_bytes(a.read_bytes()[:-1] + b"\x00")                                # 備份檔被動過
        with self.assertRaises(device.DeviceError):
            device.verify_backup_manifest(a)
        x, y = self.dir / "x-a.bin", self.dir / "x-b.bin"
        x.write_bytes(b"\xff" * 0x800000)
        y.write_bytes(b"\xff" * 0x7fffff + b"\x00")
        with self.assertRaises(device.DeviceError) as cm:
            device.finish_backup(x, y, 0x800000)
        self.assertIn("不同", str(cm.exception))
        y.write_bytes(b"\xff" * 0x800000)
        with self.assertRaises(device.DeviceError) as cm:
            device.finish_backup(x, y, 0x800000)
        self.assertIn("分區表", str(cm.exception))

    def test_flash_is_blocked_without_a_verified_backup_and_for_test_images(self):
        steps, extra, problems = device.flash_plan("epd154g", "/dev/ttyACM0", self.dir / "none.bin")
        self.assertTrue(any("已驗證的備份" in p for p in problems))
        bd = self.dir / "build"
        bd.mkdir()
        (bd / "build-info.json").write_text(json.dumps({"board": "x", "values": "test", "app_sha256": "0"}))
        (bd / "flash_args").write_text("--flash_mode dio --flash_freq 80m --flash_size 8MB\n0x0 bootloader/bootloader.bin\n0x20000 app.bin\n")
        a, meta = self.verified_backup()
        with mock.patch.object(device, "build_dir", return_value=bd):
            steps, extra, problems = device.flash_plan("epd154g", "/dev/ttyACM0", a)
            self.assertEqual(len(problems), 1)
            self.assertIn("假值", problems[0])
            (bd / "build-info.json").write_text(json.dumps({"board": "x", "values": "real", "app_sha256": "0"}))
            steps, extra, problems = device.flash_plan("epd154g", "/dev/ttyACM0", a)
            self.assertEqual(problems, [])
            self.assertEqual(extra["backup_sha256"], meta["sha256"])
            verify = steps[3][1]
            self.assertEqual(verify[verify.index("verify_flash"):], ["verify_flash", "0x0", "bootloader/bootloader.bin", "0x20000", "app.bin"])
            self.assertNotIn("erase_flash", [t for _, c in steps if c for t in c])      # 不整顆清掉
            self.assertEqual(sum("write_flash" in c for _, c in steps if c), 1)

    def test_restore_writes_the_whole_backup_back_at_zero(self):
        a, meta = self.verified_backup()
        steps, extra, problems = device.restore_plan("epd154g", "/dev/ttyACM0", a)
        self.assertEqual(problems, [])
        w = steps[2][1]
        self.assertEqual(w[w.index("write_flash"):], ["write_flash", "--flash_mode", "keep", "--flash_size", "keep", "0x0", str(a)])

    def test_mac_prefix_check(self):
        log = self.dir / "l.log"
        log.write_text("Chip is ESP32-S3\nMAC: 02:00:5e:00:01:06\n")
        self.assertTrue(device.mac_ok(log, "70:04:1d"))
        log.write_text("MAC: a4:cb:8f:00:00:01\n")                                  # 另一塊板子（RLCD-4.2）
        self.assertFalse(device.mac_ok(log, "70:04:1d"))

    def test_flash_size_check_tells_16mb_from_8mb(self):
        log = self.dir / "f.log"
        log.write_text("Detected flash size: 16MB\n")
        self.assertTrue(device.flash_ok(log, 0x1000000))
        self.assertFalse(device.flash_ok(log, 0x800000))                            # 3.49 的板子拿去當電子紙燒
        log.write_text("Detected flash size: 8MB\n")
        self.assertTrue(device.flash_ok(log, 0x800000))
        self.assertFalse(device.flash_ok(log, 0x1000000))                            # 電子紙的板子拿去當 3.49 燒
        log.write_text("no size line here\n")
        self.assertFalse(device.flash_ok(log, 0x800000))                             # 讀不到也算不合：不敢動

    def test_run_steps_stops_when_the_board_is_not_the_one_we_want(self):
        log = self.dir / "r.log"

        def fake_run(cmd, cwd, log_path, timeout=0):
            Path(log_path).write_text("MAC: 02:00:5e:00:01:05\nDetected flash size: 16MB\n")
            return 0

        steps = [("id", ["python", "-m", "esptool", "chip_id"]),
                 ("size", ["python", "-m", "esptool", "flash_id"]),
                 ("write", ["python", "-m", "esptool", "write_flash"])]
        with mock.patch.object(device, "idf_run", side_effect=fake_run):
            res = device.run_steps(steps, ROOT, log, "28:84:85", 0x1000000)
        self.assertEqual([r for _, r in res], [0, 0, 0])                             # 3.49 配 3.49：放行
        with mock.patch.object(device, "idf_run", side_effect=fake_run):
            res = device.run_steps(steps, ROOT, log, "70:04:1d", 0x800000)
        self.assertEqual([r for _, r in res], [98])                                  # MAC 不對：第一步就停，沒寫入
        with mock.patch.object(device, "idf_run", side_effect=fake_run):
            res = device.run_steps(steps, ROOT, log, "28:84:85", 0x800000)
        self.assertEqual([r for _, r in res], [0, 97])                               # MAC 對但 flash 不對：寫入前停


class CliSafety(Tmp):
    def run_cli(self, *argv):
        with mock.patch.object(device, "idf_run", side_effect=AssertionError("不該執行任何指令")) as m, \
                mock.patch("subprocess.run", side_effect=AssertionError("不該跑子行程")), \
                mock.patch("builtins.print") as pr:
            try:
                rc = cli_main.main(list(argv))
            except AssertionError:
                raise
        return rc, m, pr

    def test_plans_are_the_default_and_touch_nothing(self):
        for cmd in ("backup", "flash", "restore"):
            extra = ["--backup", str(self.dir / "n.bin")] if cmd != "backup" else ["--out", str(self.dir)]
            with mock.patch.object(device, "build_dir", return_value=self.dir):
                rc, m, _ = self.run_cli("device", cmd, "epd154g", *extra)
            m.assert_not_called()

    def test_execute_waits_for_the_board_and_refuses_without_touching_anything(self):
        with mock.patch.object(device, "wait_and_enter_download", side_effect=device.DeviceError("沒板子")):
            rc, m, _ = self.run_cli("device", "backup", "epd154g", "--execute", "--out", str(self.dir))
        self.assertNotEqual(rc, 0)
        m.assert_not_called()
        with mock.patch.object(device, "build_dir", return_value=self.dir):
            rc, m, _ = self.run_cli("device", "flash", "epd154g", "--port", "/dev/ttyACM0", "--execute", "--backup", str(self.dir / "n.bin"))
        self.assertNotEqual(rc, 0)
        m.assert_not_called()                                                         # 沒有驗證過的備份：一個指令都沒跑

    def test_doctor_lists_ports_without_opening_them(self):
        with mock.patch.object(device, "list_ports", return_value=[{"path": "/dev/ttyACM0"}]):
            items = device.doctor_checks()
        self.assertTrue(any(n == "序列埠" for n, *_ in items))
        src = (device.ROOT / "cli" / "device.py").read_text()
        self.assertNotIn("import serial", src)                                        # 這個檔案沒有任何開序列埠的程式碼（只經 esptool 子行程）


if __name__ == "__main__":
    unittest.main()


class NoButtonFlow(unittest.TestCase):
    def test_pick_port_prefers_the_matching_serial(self):
        ports = [{"path": "/dev/ttyACM0",
                  "by_id": "usb-Espressif_USB_JTAG_serial_debug_unit_02:00:5E:00:01:08-if00"},
                 {"path": "/dev/ttyUSB0", "by_id": "usb-Silicon_Labs_CP2102_00:11:22-if00-port0"}]
        self.assertEqual(device.pick_port(ports, "70:04:1d"), "/dev/ttyACM0")

    def test_pick_port_needs_disambiguation_when_several_match(self):
        ports = [{"path": "/dev/ttyACM0", "by_id": "usb-X_02:00:5E:00:01:0A-if00"},
                 {"path": "/dev/ttyACM1", "by_id": "usb-Y_02:00:5e:00:01:07-if00"}]
        with self.assertRaises(device.DeviceError):
            device.pick_port(ports, "70:04:1d")

    def test_pick_port_rejects_unknown_boards(self):
        with self.assertRaises(device.DeviceError):
            device.pick_port([{"path": "/dev/ttyACM0", "by_id": "usb-Other_00:11:22-if00"}], "70:04:1d")

    def test_pick_port_returns_none_when_nothing_is_plugged(self):
        self.assertIsNone(device.pick_port([], "70:04:1d"))

    def test_wait_gives_up_after_the_timeout(self):
        with mock.patch.object(device, "list_ports", return_value=[]):
            with self.assertRaises(device.DeviceError):
                device.wait_and_enter_download({"chip": "esp32s3"}, None, "70:04:1d", 0, "/tmp/x.log",
                                               lambda m: None, poll_s=0)

    def test_wait_retries_after_the_device_falls_asleep(self):
        seen = {"n": 0}

        def fake_ports():
            seen["n"] += 1
            return [] if seen["n"] < 3 else [{"path": "/dev/ttyACM0",
                                              "by_id": "usb-Espressif_02:00:5E:00:01:08-if00"}]

        with mock.patch.object(device, "list_ports", side_effect=fake_ports), \
                mock.patch.object(device, "read_mac_via_esptool", return_value="02:00:5e:00:01:03"):
            got = device.wait_and_enter_download({"chip": "esp32s3"}, None, "70:04:1d", 30, "/tmp/x.log",
                                                 lambda m: None, poll_s=0)
        self.assertEqual(got, "/dev/ttyACM0")
        self.assertGreaterEqual(seen["n"], 3)

    def test_wrong_board_is_refused_not_flashed(self):
        with mock.patch.object(device, "list_ports",
                               return_value=[{"path": "/dev/ttyACM0", "by_id": "usb-X_00:11:22-if00"}]), \
                mock.patch.object(device, "read_mac_via_esptool", return_value="aa:bb:cc:00:11:22"):
            with self.assertRaises(device.DeviceError):
                device.wait_and_enter_download({"chip": "esp32s3"}, None, "70:04:1d", 30, "/tmp/x.log",
                                               lambda m: None, poll_s=0)
