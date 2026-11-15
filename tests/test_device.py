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

    def test_backup_plan_reads_twice_and_never_hard_resets(self):
        steps, first = device.backup_plan("epd154g", "/dev/ttyACM0", self.dir)
        cmds = [c for _, c in steps if c]
        self.assertEqual([c[c.index("--after") + 2] for c in cmds], ["chip_id", "read_flash", "read_flash"])
        for c in cmds:
            self.assertEqual(c[c.index("--after") + 1], "no_reset")               # 這塊板子 hard reset 會斷電
            self.assertEqual(c[:3], ["python", "-m", "esptool"])
            self.assertNotIn("write_flash", c)                                      # 備份只讀
            self.assertNotIn("erase_flash", c)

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
            verify = steps[2][1]
            self.assertEqual(verify[verify.index("verify_flash"):], ["verify_flash", "0x0", "bootloader/bootloader.bin", "0x20000", "app.bin"])
            self.assertNotIn("erase_flash", [t for _, c in steps if c for t in c])      # 不整顆清掉
            self.assertEqual(sum("write_flash" in c for _, c in steps if c), 1)

    def test_restore_writes_the_whole_backup_back_at_zero(self):
        a, meta = self.verified_backup()
        steps, extra, problems = device.restore_plan("epd154g", "/dev/ttyACM0", a)
        self.assertEqual(problems, [])
        w = steps[1][1]
        self.assertEqual(w[w.index("write_flash"):], ["write_flash", "--flash_mode", "keep", "--flash_size", "keep", "0x0", str(a)])

    def test_mac_prefix_check(self):
        log = self.dir / "l.log"
        log.write_text("Chip is ESP32-S3\nMAC: 02:00:5e:00:01:06\n")
        self.assertTrue(device.mac_ok(log, "70:04:1d"))
        log.write_text("MAC: a4:cb:8f:00:00:01\n")                                  # 另一塊板子（RLCD-4.2）
        self.assertFalse(device.mac_ok(log, "70:04:1d"))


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

    def test_execute_needs_a_port_and_is_refused_when_conditions_are_not_met(self):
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
