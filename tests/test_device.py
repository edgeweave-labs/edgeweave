"""weave device：設定檔、計畫、拒絕條件。這裡不跑 ESP-IDF 建置（太慢，用 `weave device build`）、也不碰任何序列埠。"""
import json
import os
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from cli import device
from cli import main as cli_main
from tests.support import ROOT
from sdk_path import SDK_ROOT  # noqa: E402
from tests.paths import TEST_BOARDS  # noqa: E402


OTHER_MAC = "02:00:5e:00:00:01"                                                      # a board of none of the profiles


def made_up_mac(prefix):
    """An address with the maker's prefix of a board profile; no test holds the address of a real board."""
    return "%s:00:00:01" % prefix


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="edgeweave-dev-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def env_file(self, text, mode=0o600):
        p = self.dir / "edgeweave.env"
        p.write_text(text)
        os.chmod(p, mode)
        return p


class StubPack(Tmp):
    """A board pack made of the fixture profile of a board: board.toml, an idf/ project that names the image, and `deps/edgeweave-sdk` (a link to the SDK this test run uses).
    The `boards` setting and the build folder point into the temporary folder, so nothing under the platform's own build/ is touched."""
    KEY, BOARD, PROJECT = "metalio", "metalio-e-ink4", "edgeweave_metalio"

    def setUp(self):
        super().setUp()
        self.pack = self.dir / "stub-pack"
        (self.pack / "idf").mkdir(parents=True)
        (self.pack / "deps").mkdir()
        (self.pack / "deps" / "edgeweave-sdk").symlink_to(SDK_ROOT)
        shutil.copy(TEST_BOARDS / (self.BOARD + ".toml"), self.pack / "board.toml")
        (self.pack / "idf" / "CMakeLists.txt").write_text("project(%s)\n" % self.PROJECT)
        (self.pack / "idf" / "sdkconfig.defaults").write_text("CONFIG_A=y\n")
        env = mock.patch.dict(os.environ, {"EDGEWEAVE_BOARDS": os.pathsep.join([str(self.pack), str(TEST_BOARDS)])})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("EDGEWEAVE_DEVICE_BUILD", None)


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
        a = self.dir / "epd154g-x.bin"
        data = bytearray(b"\xff" * 0x800000)
        data[0x8000:0x8002] = b"\xaa\x50"
        a.write_bytes(bytes(data))
        meta = device.finish_backup(a, 0x800000)
        return a, meta

    def test_backup_plan_reads_once_lets_the_device_check_it_then_reboots_without_buttons(self):
        steps, first = device.backup_plan("epd154g", "/dev/ttyACM0", self.dir)
        cmds = [c for _, c in steps if c]
        self.assertEqual([c[c.index("--after") + 2] for c in cmds], ["chip_id", "flash_id", "read_flash", "verify_flash", "chip_id"])
        verify = cmds[3]
        self.assertEqual(verify[-2:], ["0x0", str(first)])                          # 整顆、同一個檔案
        self.assertEqual(cmds[2][-1], str(first))
        for opt in ("--flash_mode", "--flash_freq", "--flash_size"):                 # 不是 keep 的話 esptool 會先改映像檔頭再比，比的就不是備份檔
            self.assertEqual(verify[verify.index(opt) + 1], "keep")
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
        x = self.dir / "x.bin"
        x.write_bytes(b"\xff" * 0x7fffff)
        with self.assertRaises(device.DeviceError) as cm:
            device.finish_backup(x, 0x800000)
        self.assertIn("大小", str(cm.exception))
        x.write_bytes(b"\xff" * 0x800000)
        with self.assertRaises(device.DeviceError) as cm:
            device.finish_backup(x, 0x800000)
        self.assertIn("分區表", str(cm.exception))
        self.assertFalse(x.with_suffix(".json").exists())

    def run_backup(self, verify_rc):
        """整條 `device backup --execute`，esptool 換成假的：read_flash 寫出一份像樣的整顆 flash，verify_flash 回指定的結果。回傳 (結束碼, 執行過的 esptool 動作)。"""
        ran = []
        data = bytearray(b"\xff" * 0x800000)
        data[0x8000:0x8002] = b"\xaa\x50"

        def fake_idf_run(cmd, cwd, log, timeout=None):
            verb = next(v for v in ("chip_id", "flash_id", "read_flash", "verify_flash") if v in cmd)
            ran.append(verb)
            if verb == "read_flash":
                self.assertEqual(Path(cmd[-1]).stat().st_mode & 0o777, 0o600)          # 讀的 25 分鐘裡也不能被別人讀到，不是寫完才改
                with open(cmd[-1], "wb") as f:                                          # esptool 就是這樣寫檔
                    f.write(bytes(data))
            return verify_rc if verb == "verify_flash" else 0
        with mock.patch.object(device, "idf_run", side_effect=fake_idf_run), \
                mock.patch.object(device, "wait_and_enter_download", return_value="/dev/ttyACM0"), \
                mock.patch.object(device, "mac_ok", return_value=True), mock.patch.object(device, "flash_ok", return_value=True), \
                mock.patch("builtins.print"):
            try:
                rc = cli_main.main(["device", "backup", "epd154g", "--execute", "--out", str(self.dir)])
            except SystemExit as e:
                rc = e.code
        return rc, ran

    def test_a_backup_is_read_once_and_marked_verified_only_when_the_device_md5_matches(self):
        rc, ran = self.run_backup(verify_rc=0)
        self.assertFalse(rc)
        self.assertEqual(ran, ["chip_id", "flash_id", "read_flash", "verify_flash", "chip_id"])
        (made,) = self.dir.glob("*.bin")
        meta = device.verify_backup_manifest(made)
        self.assertTrue(meta["device_md5_matched"])
        self.assertNotIn("read_twice_identical", meta)                              # 沒有讀兩次就不能這樣寫
        self.assertEqual([p.stat().st_mode & 0o777 for p in (made, made.with_suffix(".json"))], [0o600, 0o600])   # 整顆 flash 含 Wi-Fi 密碼與裝置金鑰

    def test_a_backup_the_device_disagrees_with_is_not_verified_and_cannot_be_used(self):
        rc, ran = self.run_backup(verify_rc=2)
        self.assertTrue(rc)
        self.assertEqual(ran[-1], "verify_flash")
        (made,) = self.dir.glob("*.bin")
        self.assertFalse(made.with_suffix(".json").exists())
        with self.assertRaises(device.DeviceError):
            device.verify_backup_manifest(made)

    def test_a_backup_made_by_the_older_two_read_command_is_still_accepted(self):
        old = self.dir / "epd154g-old-a.bin"
        old.write_bytes(b"old")
        old.with_suffix(".json").write_text(json.dumps({"verified": True, "sha256": device.sha256_file(old), "size": 3, "read_twice_identical": True}))
        self.assertTrue(device.verify_backup_manifest(old)["verified"])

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
        log.write_text("Chip is ESP32-S3\nMAC: %s\n" % made_up_mac("70:04:1d"))
        self.assertTrue(device.mac_ok(log, "70:04:1d"))
        log.write_text("MAC: %s\n" % OTHER_MAC)                                  # 另一塊板子（RLCD-4.2）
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
            Path(log_path).write_text("MAC: %s\nDetected flash size: 16MB\n" % made_up_mac("28:84:85"))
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


class E1002Board(Tmp):
    """reTerminal E1002（SPEC-E1002 A2）：weave device 認得它；計畫指令用它的身分與 32MB；CH340 的序列埠認得出來；說明文字從 BOARDS 產生。"""

    def test_boards_entry_matches_the_measured_chip(self):
        key, info = device.board_info("e1002")
        self.assertEqual(key, "e1002")
        self.assertEqual((info["board"], info["chip"], info["flash_bytes"], info["mac_prefix"], info["env"]),
                         ("seeed-reterminal-e1002", "esp32s3", 0x2000000, "68:9d:d2", "edgeweave-e1002-1.env"))
        self.assertEqual(device.board_info("seeed-reterminal-e1002")[0], "e1002")             # 板子 id 也認得
        self.assertTrue((TEST_BOARDS / (info["board"] + ".toml")).is_file())
        from tests.test_firmware_ota import fake_board_packs
        fake_board_packs(self, (("e1002", "seeed-reterminal-e1002"),))          # the project name is read from a board pack: a small fake one
        self.assertEqual(device.project_name_for("e1002"), "edgeweave_e1002")                # OTA 公告的專案名要和映像的一致
        self.assertEqual(device.default_env("e1002").name, "edgeweave-e1002-1.env")          # 不和別的板子共用 secrets 檔

    def test_backup_plan_reads_all_32mb_once_and_checks_the_identity_first(self):
        steps, first = device.backup_plan("e1002", "/dev/ttyUSB0", self.dir)
        cmds = [c for _, c in steps if c]
        self.assertTrue(any("chip_id" in c for c in cmds[:1]))
        reads = [c for c in cmds if "read_flash" in c]
        self.assertEqual(len(reads), 1)
        for c in reads:
            self.assertEqual(c[c.index("read_flash") + 1:c.index("read_flash") + 3], ["0x0", "0x2000000"])
            self.assertEqual(c[c.index("--port") + 1], "/dev/ttyUSB0")
            self.assertEqual(c[c.index("--chip") + 1], "esp32s3")
        self.assertIn("68:9d:d2", steps[0][0])

    def test_flash_plan_never_runs_without_a_verified_backup_and_prints_the_whole_plan_anyway(self):
        steps, extra, problems = device.flash_plan("e1002", "/dev/ttyUSB0", self.dir / "none.bin")
        self.assertTrue(problems)                                                              # 沒有備份：--execute 會被拒絕
        cmds = [c for _, c in steps if c]
        self.assertTrue(any("write_flash" in c for c in cmds))
        self.assertTrue(any("verify_flash" in c for c in cmds))
        self.assertIn("68:9d:d2", steps[0][0])
        self.assertIn("0x2000000", steps[1][0])                                                # flash 容量檢查是 32MB，不是別板的 8／16MB

    def test_the_cli_prints_the_plan_for_e1002_and_touches_nothing(self):
        for cmd in ("backup", "flash", "restore"):
            extra = ["--backup", str(self.dir / "n.bin")] if cmd != "backup" else ["--out", str(self.dir)]
            with mock.patch.object(device, "idf_run", side_effect=AssertionError("不該執行任何指令")) as m, \
                    mock.patch("subprocess.run", side_effect=AssertionError("不該跑子行程")), \
                    mock.patch("builtins.print") as pr:
                cli_main.main(["device", cmd, "e1002", "--port", "/dev/ttyUSB0", *extra])
            m.assert_not_called()
            text = "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args)
            self.assertIn("計畫（沒有執行；加 --execute 才會做）", text)
            self.assertIn("e1002", text)

    def test_ch340_by_id_has_no_mac_so_the_board_is_recognised_by_its_usb_name(self):
        ch340 = [{"path": "/dev/ttyUSB0", "by_id": "usb-1a86_USB_Serial-if00-port0"}]
        info = device.BOARDS["e1002"]
        self.assertEqual(device.pick_port(ch340, info["mac_prefix"], info["usb_by_id"]), "/dev/ttyUSB0")
        with self.assertRaises(device.DeviceError):                                            # 不給名字就認不得（和其他板子的規則一樣：不猜）
            device.pick_port(ch340, info["mac_prefix"])
        other = [{"path": "/dev/ttyACM0", "by_id": "usb-Espressif_USB_JTAG_serial_debug_unit_%s-if00" % made_up_mac("70:04:1D")}]
        with self.assertRaises(device.DeviceError):                                            # 別塊板子不會被當成它
            device.pick_port(other, info["mac_prefix"], info["usb_by_id"])
        two = ch340 + [{"path": "/dev/ttyUSB1", "by_id": "usb-1a86_USB_Serial-if00-port1"}]
        with self.assertRaises(device.DeviceError):                                            # 兩個 CH340：要 --port 指明
            device.pick_port(two, info["mac_prefix"], info["usb_by_id"])

    def test_wait_finds_the_ch340_board_and_still_checks_the_mac(self):
        info = device.BOARDS["e1002"]
        ports = [{"path": "/dev/ttyUSB0", "by_id": "usb-1a86_USB_Serial-if00-port0"}]
        with mock.patch.object(device, "list_ports", return_value=ports), \
                mock.patch.object(device, "read_mac_via_esptool", return_value=made_up_mac(info["mac_prefix"])):
            got = device.wait_and_enter_download(info, None, info["mac_prefix"], 5, "/tmp/x.log", lambda m: None, poll_s=0)
        self.assertEqual(got, "/dev/ttyUSB0")
        with mock.patch.object(device, "list_ports", return_value=ports), \
                mock.patch.object(device, "read_mac_via_esptool", return_value=OTHER_MAC):
            with self.assertRaises(device.DeviceError):                                        # 另一塊板子的 CH340 也叫這個名字：MAC 不對就不動
                device.wait_and_enter_download(info, None, info["mac_prefix"], 5, "/tmp/x.log", lambda m: None, poll_s=0)

    def test_a_test_values_build_does_not_need_the_boards_secrets_file(self):
        """e1002 還沒有 ~/.config/edgeweave/edgeweave-e1002-1.env：--test-values 要用假值檔，不能去找那個檔案（SPEC：不需要板子、不需要 secrets 檔）。"""
        seen = []

        def fake(test_values, env_path=None):
            seen.append((test_values, env_path))
            raise device.DeviceError("stop here")

        with mock.patch.object(device, "load_values", side_effect=fake):
            for board in device.BOARDS:
                with self.assertRaises(device.DeviceError):
                    device.build(board, True)
        self.assertEqual(seen, [(True, None)] * len(device.BOARDS))
        seen.clear()
        with mock.patch.object(device, "load_values", side_effect=fake):
            with self.assertRaises(device.DeviceError):
                device.build("e1002", False)
        self.assertEqual(seen, [(False, device.default_env("e1002"))])                     # 真值建置才讀這塊板子自己的檔

    def test_help_lists_every_board_from_the_table_not_from_a_hard_coded_string(self):
        names = device.board_names()
        for k in device.BOARDS:
            self.assertIn(k, names)
        self.assertIn("e1002", device.env_help())
        self.assertIn("edgeweave-e1002-1.env", device.env_help())
        src = (ROOT / "cli" / "device.py").read_text()
        self.assertNotIn("epd154g、lcd349", src)
        self.assertNotIn('help="板子（epd154g）"', src)
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit):
            cli_main.main(["device", "flash", "--help"])
        self.assertIn("e1002", buf.getvalue())


class BoardTable(unittest.TestCase):
    """The facts about a real board are the `[device]` table of its board profile: this program has no table of its own."""

    def test_the_boards_are_read_from_the_profiles_not_written_in_the_program(self):
        self.assertEqual(sorted(device.BOARDS), ["aipassport", "e1002", "epd154g", "lcd349", "metalio"])
        src = (ROOT / "cli" / "device.py").read_text()
        for word in ("mac_prefix\": \"", "70:04:1d", "28:84:85", "68:9d:d2", "10:20:ba", "edgeweave-e1002-1.env", "usb-1a86_USB_Serial"):
            self.assertNotIn(word, src)
        info = device.BOARDS["lcd349"]
        self.assertEqual((info["board"], info["chip"], info["flash_bytes"], info["mac_prefix"], info["env"]),
                         ("waveshare-esp32-s3-touch-lcd-3.49", "esp32s3", 0x1000000, "28:84:85", "edgeweave-touchbar-1.env"))
        self.assertEqual(device.BOARDS["epd154g"]["flash_bytes"], 0x800000)                   # flash_mb of the profile, in bytes
        self.assertEqual(device.BOARDS["e1002"]["flash_bytes"], 0x2000000)

    # Prefixes the IEEE registry (MA-L) gives to Espressif, the maker of the chip of every board here. For a new board: read the address with esptool, then look the prefix up there and add it.
    ESPRESSIF = {"10:20:ba", "28:84:85", "68:9d:d2", "70:04:1d", "98:c3:77"}

    def test_the_prefix_of_a_board_is_one_the_maker_of_its_chip_has(self):
        """A slip in a prefix goes unnoticed until the real board is refused; a prefix nobody has is a slip."""
        self.assertEqual({k: device.BOARDS[k]["mac_prefix"] for k in device.BOARDS if device.BOARDS[k]["mac_prefix"] not in self.ESPRESSIF}, {})

    def test_the_ai_passport_is_known_by_the_address_its_chip_reports(self):
        prefix = device.BOARDS["aipassport"]["mac_prefix"]
        right, slip = made_up_mac("98:c3:77"), made_up_mac("98:33:77")                         # the prefix esptool read, and the one the profile had by mistake
        port = lambda mac: [{"path": "/dev/ttyACM0", "by_id": "usb-Espressif_USB_JTAG_serial_debug_unit_%s-if00" % mac.upper()}]      # noqa: E731
        self.assertEqual(device.pick_port(port(right), prefix), "/dev/ttyACM0")
        with self.assertRaises(device.DeviceError):
            device.pick_port(port(slip), prefix)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            log = Path(d) / "chip_id.log"
            log.write_text("Chip is ESP32-C3\nMAC: %s\n" % right)
            self.assertTrue(device.mac_ok(log, prefix))
            log.write_text("Chip is ESP32-C3\nMAC: %s\n" % slip)
            self.assertFalse(device.mac_ok(log, prefix))

    def test_a_model_of_my_models_cannot_define_a_board_to_flash(self):
        mine = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="edgeweave-mine-"))
        self.addCleanup(shutil.rmtree, mine, ignore_errors=True)
        text = (TEST_BOARDS / "seeed-reterminal-e1002.toml").read_text().replace('key        = "e1002"', 'key        = "mine1"').replace('id   = "seeed-reterminal-e1002"', 'id   = "my-copy"')
        (mine / "my-copy.toml").write_text(text)
        with mock.patch.dict(os.environ, {"EDGEWEAVE_BOARDS_DIR": str(mine)}):
            self.assertNotIn("mine1", device.BOARDS)
            self.assertIn("e1002", device.BOARDS)


class Layout(StubPack):
    """The build belongs to the board pack: its SDK, its build/. The platform lends its tools and writes nothing of the firmware into its own build/."""

    def run_build(self, **kw):
        idf = self.dir / "idf"
        idf.mkdir(exist_ok=True)
        (idf / "export.sh").write_text("")
        seen = {}

        def fake_idf_run(args, cwd, log, timeout=1800, env_extra=None):
            seen.update(args=[str(a) for a in args], cwd=str(cwd), env_extra=env_extra)
            out = Path(next(a for a in args if str(a).startswith("-DEW_CONFIG_DIR=")).split("=", 1)[1]).parent
            (out / ("edgeweave_%s.bin" % self.KEY)).write_bytes(b"image")
            Path(log).write_text("")
            return 0

        env = {"EDGEWEAVE_IDF_DIR": str(idf)}
        env.update(kw.pop("env", {}))
        with mock.patch.dict(os.environ, env), mock.patch.object(device, "idf_run", side_effect=fake_idf_run):
            res = device.build(self.KEY, True, **kw)
        return res, seen

    def test_a_build_uses_the_packs_sdk_and_writes_into_the_pack(self):
        before = (ROOT / "build" / "fw").exists()
        res, seen = self.run_build()
        build = self.pack / "build"
        self.assertEqual(res["build_dir"], str(build / "fw" / "idf-metalio"))
        self.assertEqual(seen["cwd"], str(self.pack / "idf"))
        self.assertEqual(seen["env_extra"], {"EDGEWEAVE_BUILD": str(build), "EDGEWEAVE_SDK": str(self.pack / "deps" / "edgeweave-sdk"),
                                                     "IDF_TARGET": "esp32s3"})   # the platform's tools run on the pack's SDK, target from the board's chip
        self.assertIn("-DEW_GEN_DIR=%s" % (build / "gen"), seen["args"])
        self.assertIn("-DEW_RT_EMBED_C=%s" % (build / "rt_embed.c"), seen["args"])
        self.assertIn("-DEW_PLATFORM=%s" % ROOT, seen["args"])
        for a in seen["args"]:                                  # nothing else points into the platform
            if a.startswith("-DEW_") and "PLATFORM" not in a:
                self.assertTrue(a.split("=", 1)[1].startswith(str(build)), a)
        for f in ("gen/weave_contract.h", "gen/board_metalio.h", "rt_embed.c", "fw/idf-metalio/build-info.json"):
            self.assertTrue((build / f).is_file(), f)
        info = json.loads((build / "fw" / "idf-metalio" / "build-info.json").read_text())
        self.assertEqual(info["project_git"], "")                # a temporary folder is no repository; the keys are there
        self.assertIn("sdk_git", info)
        self.assertEqual((ROOT / "build" / "fw").exists(), before)                             # the platform's build/fw is not touched
        self.assertEqual(device.build_dir("metalio"), build / "fw" / "idf-metalio")           # flash, OTA and the node name look in the same place
        self.assertEqual(device.build_dir("metalio", rescue=True), build / "fw" / "idf-metalio-rescue")

    def test_the_build_folder_can_be_moved_for_tests(self):
        where = self.dir / "elsewhere"
        res, seen = self.run_build(env={"EDGEWEAVE_DEVICE_BUILD": str(where)})
        self.assertEqual(res["build_dir"], str(where / "metalio" / "fw" / "idf-metalio"))
        self.assertFalse((self.pack / "build").exists())
        self.assertEqual(seen["env_extra"]["EDGEWEAVE_BUILD"], str(where / "metalio"))
        with mock.patch.dict(os.environ, {"EDGEWEAVE_DEVICE_BUILD": str(where)}):
            self.assertEqual(device.build_dir("metalio"), where / "metalio" / "fw" / "idf-metalio")

    def test_a_pack_without_its_sdk_is_refused_and_a_different_sdk_gets_one_line(self):
        (self.pack / "deps" / "edgeweave-sdk").unlink()
        with self.assertRaises(device.DeviceError) as cm:
            self.run_build()
        self.assertIn("submodule update", str(cm.exception))
        (self.pack / "deps" / "edgeweave-sdk").symlink_to(SDK_ROOT)
        heads = {str(self.pack / "deps" / "edgeweave-sdk"): "a" * 40, str(SDK_ROOT): "b" * 40}
        with mock.patch.object(device.devboards, "git_head", side_effect=lambda p, short=False: (heads.get(str(p), "") or "")[:7 if short else 40]), \
                mock.patch("sys.stderr") as err:
            res, _ = self.run_build()
        self.assertTrue(res["ok"])                                                              # builds anyway
        self.assertTrue(res["sdk_differs"])
        said = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("aaaaaaa", said)
        self.assertIn("bbbbbbb", said)
        self.assertEqual(said.strip().count("\n"), 0)                                            # one line

    def test_the_same_sdk_prints_nothing(self):
        with mock.patch("sys.stderr") as err:
            res, _ = self.run_build()
        self.assertFalse(res["sdk_differs"])
        self.assertEqual("".join(c.args[0] for c in err.write.call_args_list), "")


class SdkOpts(StubPack):
    """`weave device build --sdk-opt CONFIG_X=y`：試驗用的 sdkconfig 覆蓋（Metalio 的 EW_EPD_BENCH）。格式嚴格、開關會讓 sdkconfig 重產、試驗映像不能 OTA 公告。"""

    def test_only_well_formed_config_lines_are_accepted(self):
        self.assertEqual(device.check_sdk_opts(["CONFIG_EW_EPD_BENCH=y", "CONFIG_X_1=n", "CONFIG_N=12", "CONFIG_H=0x10", 'CONFIG_S="a b"']),
                         ["CONFIG_EW_EPD_BENCH=y", "CONFIG_X_1=n", "CONFIG_N=12", "CONFIG_H=0x10", 'CONFIG_S="a b"'])
        for bad in ("EW_EPD_BENCH=y", "CONFIG_X", "CONFIG_X=yes", "CONFIG_X=y\nCONFIG_Y=y", "CONFIG_x=y", 'CONFIG_S="a\\"', "CONFIG_X=y # c", ""):
            with self.assertRaises(device.DeviceError, msg=repr(bad)):
                device.check_sdk_opts([bad])

    def test_toggling_an_option_regenerates_the_sdkconfig(self):
        proj = self.dir / "proj"
        out = self.dir / "out"
        proj.mkdir()
        out.mkdir()
        (proj / "sdkconfig.defaults").write_text("CONFIG_A=y\n")
        self.assertFalse(device.refresh_sdkconfig(proj, out))                  # 第一次：沒有舊的 sdkconfig 可丟
        (out / "sdkconfig").write_text("# CONFIG_EW_EPD_BENCH is not set\n")
        self.assertFalse(device.refresh_sdkconfig(proj, out))                  # 沒變就不重產
        self.assertTrue(device.refresh_sdkconfig(proj, out, b"CONFIG_EW_EPD_BENCH=y\n"))   # 加了選項：丟掉舊的（舊的「is not set」也算有值）
        self.assertFalse((out / "sdkconfig").exists())
        (out / "sdkconfig").write_text("x")
        self.assertFalse(device.refresh_sdkconfig(proj, out, b"CONFIG_EW_EPD_BENCH=y\n"))
        self.assertTrue(device.refresh_sdkconfig(proj, out))                   # 拿掉選項：也重產

    def test_the_cli_takes_repeatable_sdk_opts_and_the_build_passes_them_on(self):
        src = (ROOT / "cli" / "device.py").read_text()
        self.assertIn('"--sdk-opt", action="append"', src)
        self.assertIn("sdk_opts=a.sdk_opt", src)
        self.assertIn('"-DSDKCONFIG_DEFAULTS=%s" % (project / "sdkconfig.defaults") + (";%s" % overlay if sdk_opts else "")', src)   # 專案的 defaults 在前、覆蓋在後；沒有覆蓋時也明寫（CMake 快取）

    def test_an_image_built_with_sdk_opts_cannot_be_published_for_ota(self):
        bd = device.build_dir("metalio")
        bd.mkdir(parents=True, exist_ok=True)
        (bd / "build-info.json").write_text(json.dumps({"values": "real", "fw_version": "v0.0.1", "sdk_opts": ["CONFIG_EW_EPD_BENCH=y"]}))
        with self.assertRaises(device.DeviceError) as cm:
            device.ota_publish(None, None, str(self.dir / "state"), "metalio")
        self.assertIn("--sdk-opt", str(cm.exception))


class MetalioBoard(Tmp):
    """Metalio E-Ink 4（SPEC-METALIO、計畫 Task 1）：weave device 認得 metalio；計畫指令用它的身分與 16MB；USB 是內建 USB-Serial/JTAG（by-id 帶 MAC）。"""

    def test_boards_entry_matches_the_measured_chip(self):
        key, info = device.board_info("metalio")
        self.assertEqual(key, "metalio")
        self.assertEqual((info["board"], info["chip"], info["flash_bytes"], info["mac_prefix"], info["env"]),
                         ("metalio-e-ink4", "esp32s3", 0x1000000, "10:20:ba", "edgeweave-metalio-1.env"))
        self.assertEqual(device.board_info("metalio-e-ink4")[0], "metalio")                   # 板子 id 也認得
        self.assertTrue((TEST_BOARDS / (info["board"] + ".toml")).is_file())
        self.assertNotIn("usb_by_id", info)                                                   # 內建 USB-Serial/JTAG：序號就是 MAC，不需要名字提示
        self.assertEqual(device.default_env("metalio").name, "edgeweave-metalio-1.env")      # 不和別的板子共用 secrets 檔

    def test_the_plan_names_16mb_the_project_and_the_mac_prefix_and_runs_nothing(self):
        steps, extra, problems = device.flash_plan("metalio", "/dev/ttyACM0", self.dir / "none.bin")
        self.assertTrue(problems)                                                              # 沒有備份：--execute 會被拒絕
        text = "\n".join(d for d, _ in steps)
        self.assertIn("0x1000000", text)                                                       # flash 容量檢查是 16MB
        self.assertIn("10:20:ba", steps[0][0])
        for cmd in ("backup", "flash", "restore"):
            extra = ["--backup", str(self.dir / "n.bin")] if cmd != "backup" else ["--out", str(self.dir)]
            with mock.patch.object(device, "idf_run", side_effect=AssertionError("不該執行任何指令")) as m, \
                    mock.patch("subprocess.run", side_effect=AssertionError("不該跑子行程")), \
                    mock.patch("builtins.print") as pr:
                cli_main.main(["device", cmd, "metalio", "--port", "/dev/ttyACM0", *extra])
            m.assert_not_called()
            out = "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args)
            self.assertIn("計畫（沒有執行；加 --execute 才會做）", out)
            self.assertIn("0x1000000", out) if cmd != "restore" else None

    def test_the_usb_jtag_by_id_carries_the_mac_so_the_board_is_picked_without_a_hint(self):
        ports = [{"path": "/dev/ttyACM0", "by_id": "usb-Espressif_USB_JTAG_serial_debug_unit_%s-if00" % made_up_mac("10:20:BA")}]
        self.assertEqual(device.pick_port(ports, device.BOARDS["metalio"]["mac_prefix"]), "/dev/ttyACM0")

    def test_metalio_reboots_with_watchdog_reset_because_hard_reset_leaves_it_in_rom_download(self):
        """2026-11-24 真機：hard_reset 會停在 ROM 下載模式（boot:0x3），只有 watchdog_reset 正常開機。其他板子維持 hard_reset。"""
        self.assertEqual(device.BOARDS["metalio"]["reset_after"], "watchdog_reset")
        for k, v in device.BOARDS.items():
            if k != "metalio":
                self.assertEqual(v["reset_after"], "hard_reset")                               # 別的板子不動（[device] 沒寫就是預設）
        backup = self.dir / "m.bin"
        for k in device.BOARDS:
            want = "watchdog_reset" if k == "metalio" else "hard_reset"
            plans = [device.backup_plan(k, "/dev/ttyACM0", self.dir)[0],
                     device.flash_plan(k, "/dev/ttyACM0", backup)[0],
                     device.restore_plan(k, "/dev/ttyACM0", backup)[0]]
            for steps in plans:
                title, last = steps[-1]
                self.assertEqual(last[last.index("--after") + 1], want, k)
                for _, c in steps[:-1]:
                    if c:
                        self.assertEqual(c[c.index("--after") + 1], "no_reset")               # 中間步驟仍不斷電
                if k == "metalio":
                    self.assertNotIn("已在真機驗證 hard reset 會正常開機", title)              # 標題不能再說謊
                    self.assertIn("watchdog_reset", title)


class MetalioRescueFlash(Tmp):
    """救援映像進 factory 的燒錄計畫（M7）：寫 factory 0x20000、清 otadata、驗證、最後一步 watchdog_reset。"""

    def setUp(self):
        super().setUp()
        self.bd = self.dir / "rescue-build"
        self.bd.mkdir()
        self.app = self.bd / "edgeweave_metalio.bin"
        self.app.write_bytes(b"\xe9" + b"\0" * 5000)
        self.info = {"values": "real", "role": "rescue", "fw_version": "v0.0.0-rescue", "sdk_opts": ["CONFIG_EW_RESCUE_IMAGE=y"],
                     "app_sha256": device.sha256_file(self.app)}
        (self.bd / "build-info.json").write_text(json.dumps(self.info))
        self.backup = self.dir / "m.bin"
        self.backup.write_bytes(b"\0" * 100)
        self.backup.with_suffix(".json").write_text(json.dumps({"verified": True, "sha256": device.sha256_file(self.backup), "size": 100}))
        p = mock.patch.object(device, "build_dir", lambda key, rescue=False: self.bd if rescue else self.dir / "main-build")
        p.start()
        self.addCleanup(p.stop)

    def plan(self):
        return device.flash_plan("metalio", "/dev/ttyACM0", self.backup, rescue=True)

    def test_metalio_flash_rescue_plan(self):
        steps, extra, problems = self.plan()
        self.assertEqual(problems, [])
        cmds = [c for _, c in steps if c]
        write = next(c for c in cmds if "write_flash" in c)
        self.assertEqual(write[write.index("write_flash") + 1:][-2:], ["0x20000", str(self.app)])          # factory ← 救援映像
        self.assertNotIn("0x0", write[write.index("write_flash"):])                                      # 不碰 bootloader 與分區表
        erase = next(c for c in cmds if "erase_region" in c)
        self.assertEqual(erase[erase.index("erase_region") + 1:], ["0x10000", "0x2000"])                # 清 otadata
        self.assertLess(cmds.index(write), cmds.index(erase))
        verify = next(c for c in cmds if "verify_flash" in c)
        self.assertEqual(verify[verify.index("verify_flash") + 1:], ["0x20000", str(self.app)])
        last = steps[-1][1]
        self.assertEqual(last[last.index("--after") + 1], "watchdog_reset")                              # 最後一步：這塊板子 hard_reset 會停在下載模式
        for c in cmds[:-1]:
            self.assertEqual(c[c.index("--after") + 1], "no_reset")
        self.assertEqual(extra["image_role"], "rescue")

    def test_the_plan_refuses_what_is_not_a_real_rescue_build_or_has_no_backup(self):
        self.info["values"] = "test"
        (self.bd / "build-info.json").write_text(json.dumps(self.info))
        self.assertTrue(any("假值" in p for p in self.plan()[2]))
        self.info.update(values="real", role="main")
        (self.bd / "build-info.json").write_text(json.dumps(self.info))
        self.assertTrue(any("救援映像" in p for p in self.plan()[2]))
        self.info.update(role="rescue", app_sha256="0" * 64)
        (self.bd / "build-info.json").write_text(json.dumps(self.info))
        self.assertTrue(any("sha256" in p for p in self.plan()[2]))
        self.backup.with_suffix(".json").unlink()
        self.assertTrue(any("備份" in p for p in self.plan()[2]))

    def test_a_board_without_a_rescue_image_has_no_rescue_plan(self):
        with self.assertRaises(device.DeviceError):
            device.flash_plan("epd154g", "/dev/ttyACM0", self.backup, rescue=True)

    def test_the_cli_prints_the_plan_and_runs_nothing(self):
        with mock.patch.object(device, "idf_run", side_effect=AssertionError("不該執行任何指令")), \
                mock.patch("subprocess.run", side_effect=AssertionError("不該跑子行程")), mock.patch("builtins.print") as pr:
            cli_main.main(["device", "flash", "metalio", "--rescue", "--port", "/dev/ttyACM0", "--backup", str(self.backup)])
        out = "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args)
        self.assertIn("計畫（沒有執行；加 --execute 才會做）", out)
        self.assertIn("erase_region", out)

    def test_ordinary_flash_still_refuses_the_rescue_build_dir(self):
        # 一般燒錄看 build/fw/idf-metalio（不是 -rescue）：救援映像不會被當成一般韌體燒進 OTA／factory 起點
        steps, extra, problems = device.flash_plan("metalio", "/dev/ttyACM0", self.backup)
        self.assertTrue(any("還沒有建置" in p for p in problems))


class PortSymlink(unittest.TestCase):
    """--port 常給 /dev/serial/by-id/... 的符號連結，list_ports() 回的是真實路徑（/dev/ttyACM0）：要比對真實路徑。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.real = os.path.join(self.tmp, "ttyACM0")
        Path(self.real).write_text("")
        self.link = os.path.join(self.tmp, "usb-Espressif_USB_JTAG_serial_debug_unit_%s-if00" % made_up_mac("10:20:BA"))
        os.symlink(self.real, self.link)
        self.ports = [{"path": self.real, "by_id": "x"}]

    def test_wait_accepts_a_by_id_symlink_and_keeps_the_users_path_for_esptool(self):
        said = []
        with mock.patch.object(device, "list_ports", return_value=self.ports), \
                mock.patch.object(device, "read_mac_via_esptool", return_value=made_up_mac("10:20:ba")):
            got = device.wait_and_enter_download({"chip": "esp32s3"}, self.link, "10:20:ba", 0, "/tmp/x.log",
                                                 said.append, poll_s=0)
        self.assertEqual(got, self.link)                                                       # 沒有等到逾時就找到了

    def test_wait_does_not_hammer_a_symlinked_port_that_fails_to_connect(self):
        calls = {"n": 0}

        def fake_mac(*a):
            calls["n"] += 1
            return None
        with mock.patch.object(device, "list_ports", return_value=self.ports), \
                mock.patch.object(device, "read_mac_via_esptool", side_effect=fake_mac):
            with self.assertRaises(device.DeviceError):
                device.wait_and_enter_download({"chip": "esp32s3"}, self.link, "10:20:ba", 0.3, "/tmp/x.log",
                                               lambda m: None, poll_s=0.01)
        self.assertEqual(calls["n"], 1)                                                        # 試過沒連上就等下次醒來，不是每輪重試

    def test_wake_accepts_a_by_id_symlink(self):
        hub = Path(self.tmp) / "hub.json"                                                      # the Live Hub of this test: no Hub has to run on the machine
        hub.write_text("{}")
        verify = mock.Mock(return_value=None)
        with mock.patch.dict(os.environ, {"EDGEWEAVE_STATE_DIR": self.tmp}), \
                mock.patch.object(device, "list_ports", return_value=self.ports), \
                mock.patch.object(device, "send_wake") as sw, \
                mock.patch.object(device, "_wake_verify", new=verify), \
                mock.patch("asyncio.run", return_value={"ok": True}):
            device.wake("metalio", self.link, 0, 1, types.SimpleNamespace(hub_file=None, state_dir=None), lambda m: None)
        sw.assert_called_once_with(self.link)
        self.assertEqual(str(verify.call_args.args[0]), str(hub))                            # EDGEWEAVE_STATE_DIR says which Hub, as for every other verb


class EspIdf(Tmp):
    """Where ESP-IDF is looked for: only places that Espressif's own installation makes, so that it works on any machine."""

    def setUp(self):
        super().setUp()
        self.home, self.tools = self.dir / "home", self.dir / "home" / ".espressif"
        self.tools.mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        for k in ("EDGEWEAVE_IDF_DIR", "IDF_PATH", "IDF_TOOLS_PATH"):
            os.environ.pop(k, None)

    def idf(self, name, version=device.IDF_VERSION):
        d = self.dir / name
        d.mkdir(parents=True)
        (d / "export.sh").write_text("")
        (d / "version.txt").write_text(version + "\n")                                         # what a release archive carries; a clone has the tag
        return d

    def register(self, *dirs, root=None):
        """What Espressif's install.sh writes: one record for each ESP-IDF, with a version of two numbers only."""
        (root or self.tools).joinpath("idf-env.json").write_text(json.dumps(
            {"idfInstalled": {"%s-v5.5" % d: {"version": "5.5", "path": str(d), "features": ["core"], "targets": ["esp32s3"]} for d in dirs}}))

    def check(self):
        with mock.patch.object(device, "list_ports", return_value=[]):
            return next(x for x in device.doctor_checks() if x[0] == "ESP-IDF")

    def test_an_installed_one_is_found_wherever_it_is(self):
        self.register(self.dir / "gone", self.idf("other", "v5.5.1"), self.idf("anywhere/right"))
        self.assertEqual(device.idf_dir(), self.dir / "anywhere" / "right")                     # 5.5.1 is recorded as 5.5 too
        self.assertEqual(self.check()[1], "ok")

    def test_a_clone_is_known_by_its_tag(self):
        d = self.idf("clone")
        (d / "version.txt").unlink()
        self.register(d)
        self.assertNotEqual(device.idf_dir(), d)                                               # no tag, no version: not taken
        for a in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"], ["tag", device.IDF_VERSION]):
            subprocess.run(["git", "-C", str(d)] + a, check=True, capture_output=True)
        self.assertEqual(device.idf_dir(), d)

    def test_the_tools_folder_can_be_moved(self):
        root = self.dir / "tools-elsewhere"
        gcc = root / "tools" / "xtensa-esp-elf" / "x" / "xtensa-esp-elf" / "bin" / "xtensa-esp32s3-elf-gcc"
        gcc.parent.mkdir(parents=True)
        gcc.write_text("")
        gcc.chmod(0o755)
        self.register(self.idf("right"), root=root)
        with mock.patch.dict(os.environ, {"IDF_TOOLS_PATH": str(root)}), mock.patch.object(device, "list_ports", return_value=[]):
            self.assertEqual(device.idf_dir(), self.dir / "right")
            self.assertIn(str(gcc), [x[2] for x in device.doctor_checks()])

    def test_an_activated_one_is_used_when_it_is_the_right_version(self):
        self.register(self.idf("registered"))
        with mock.patch.dict(os.environ, {"IDF_PATH": str(self.idf("active"))}):
            self.assertEqual(device.idf_dir(), self.dir / "active")
        with mock.patch.dict(os.environ, {"IDF_PATH": str(self.idf("old", "v5.4"))}):
            self.assertEqual(device.idf_dir(), self.dir / "registered")

    def test_a_named_one_is_never_replaced(self):
        self.register(self.idf("right"))
        with mock.patch.dict(os.environ, {"EDGEWEAVE_IDF_DIR": str(self.dir / "nowhere")}):
            self.assertEqual(device.idf_dir(), self.dir / "nowhere")
            name, state, text, fix = self.check()
        self.assertEqual(state, "missing")
        self.assertIn("EDGEWEAVE_IDF_DIR", fix)
        self.assertNotIn("git clone", fix)                                                     # installing one more would not help: the name wins

    def test_a_broken_record_counts_as_none(self):
        for text in ("{", "[]", '{"idfInstalled": []}', '{"idfInstalled": {"a": 1, "b": {"path": 2}}}'):
            (self.tools / "idf-env.json").write_text(text)
            self.assertEqual(device.idf_dir(), self.home / "esp" / ("esp-idf-" + device.IDF_VERSION), text)

    def test_what_to_do_without_one_works_on_a_machine_that_has_nothing_of_ours(self):
        name, state, text, fix = self.check()
        self.assertEqual(state, "missing")
        where = str(self.home / "esp" / ("esp-idf-" + device.IDF_VERSION))
        self.assertIn("git clone -b %s --depth 1 --recurse-submodules --shallow-submodules https://github.com/espressif/esp-idf.git %s" % (device.IDF_VERSION, where), fix)
        self.assertIn("%s/install.sh esp32s3" % where, fix)
        d = self.idf("home/esp/esp-idf-" + device.IDF_VERSION)                                  # done as told: found, even before install.sh has recorded it
        self.assertEqual((device.idf_dir(), self.check()[1]), (d, "ok"))

    def test_nothing_that_ships_names_a_folder_of_our_own_machines(self):
        hits = [str(f.relative_to(ROOT)) for top in ("bin", "boardai", "cli", "config", "hub", "i18n", "plugins", "tools", "vibe", "workbench")
                for f in sorted((ROOT / top).rglob("*")) if f.is_file() and f.suffix in ("", ".py", ".json", ".toml", ".js", ".sh", ".example")
                and "~/Projects" in f.read_text(encoding="utf-8", errors="replace")]
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()


class NoButtonFlow(unittest.TestCase):
    def test_pick_port_prefers_the_matching_serial(self):
        ports = [{"path": "/dev/ttyACM0",
                  "by_id": "usb-Espressif_USB_JTAG_serial_debug_unit_%s-if00" % made_up_mac("70:04:1D")},
                 {"path": "/dev/ttyUSB0", "by_id": "usb-Silicon_Labs_CP2102_00:11:22-if00-port0"}]
        self.assertEqual(device.pick_port(ports, "70:04:1d"), "/dev/ttyACM0")

    def test_pick_port_needs_disambiguation_when_several_match(self):
        ports = [{"path": "/dev/ttyACM0", "by_id": "usb-X_70:04:1D:00:00:01-if00"},
                 {"path": "/dev/ttyACM1", "by_id": "usb-Y_70:04:1d:00:00:02-if00"}]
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
                                              "by_id": "usb-Espressif_%s-if00" % made_up_mac("70:04:1D")}]

        with mock.patch.object(device, "list_ports", side_effect=fake_ports), \
                mock.patch.object(device, "read_mac_via_esptool", return_value=made_up_mac("70:04:1d")):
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
