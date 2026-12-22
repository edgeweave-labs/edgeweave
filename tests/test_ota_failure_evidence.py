"""韌體更新失敗的證據（2026-11-26／27 metalio-1 連續三版開機失敗）：公告時保存那一版的 ELF、Hub 存當機紀錄時用它解碼、被退回（rejected）的記錄連上當機紀錄、CLI 用一句話說為什麼。

用一個小的假 ELF（任意位元組，sha256 寫進假映像的 app desc）和一支假的 addr2line（真的被當成外部程式執行）；Hub 與假裝置是真的。
"""
import asyncio
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from hub import crashdecode, msg, nodehealth
from hub.hub import Hub
from hub.firmware import FirmwareManager
from tests.fake_device.node import FakeDevice
from tests.support import ROOT
from tests.support_fw import EPD_BOARD, fake_addr2line, fake_app_image
from tests.test_firmware_ota import fake_board_packs
from tests.test_firmware_update_ui import Fake, NODE, run, setup, status

ELF = b"\x7fELF fake symbol file " + bytes(range(256)) * 40
SHA = hashlib.sha256(ELF).hexdigest()
APP = SHA[:8]
LINES = ["task=nimble_host cause=0 IllegalInstruction pc=0x40383871 vaddr=0x00000000 reset=panic app=%s" % APP,
         "bt 0x40383871 0x40383805 0x4038b7da"]
TABLE = {"0x40383871": [("ble_gatts_register_svcs", "/idf/components/bt/host/src/ble_gatts.c:1723")],
         "0x40383805": [("ew_ble_gatt_add", "/proj/main/ew_ble_gatt.cpp:331")],
         "0x4038b7da": [("inl_helper", "/proj/util.h:10 (discriminator 3)"), ("caller_fn", "/proj/main/call.c:55")]}
SENTENCE_FRAMES = "ble_gatts.c:1723 ← ew_ble_gatt.cpp:331 ← util.h:10"


def tmpdir(case):
    d = Path(tempfile.mkdtemp(prefix="edgeweave-otaev-", dir="/var/tmp"))
    case.addCleanup(shutil.rmtree, d, True)
    return d


def store(fwdir, elf=ELF, board=EPD_BOARD, version="v0.2.31", at=1000.0):
    """符號檔存進 symbols/（和 `weave device ota publish` 同一條路）。"""
    p = fwdir.parent / ("%s.elf" % hashlib.sha256(elf).hexdigest()[:10])
    p.write_bytes(elf)
    image = fake_app_image(elf_sha=hashlib.sha256(elf).hexdigest())
    return crashdecode.store_elf(fwdir, image, p, board, version, clock=lambda: at)


class PublishKeepsTheSymbols(unittest.TestCase):
    def setUp(self):
        self.addCleanup(msg.reset, msg.use("zh-TW"))
        fake_board_packs(self)
        self.td = tmpdir(self)
        self.build = self.td / "build"
        self.build.mkdir()

    def image(self, elf=ELF, version="v9", size=5000):
        img = self.build / "edgeweave_epd154g.bin"
        img.write_bytes(fake_app_image("edgeweave_epd154g", version, size, elf_sha=hashlib.sha256(elf).hexdigest()))
        return img

    def publish(self, img, **kw):
        from cli import device
        return device.ota_publish(str(img), "v9", str(self.td / "state"), "epd154g", **kw)

    def test_the_elf_of_the_same_build_is_kept_next_to_the_announcement_under_its_sha256(self):
        img = self.image()
        (self.build / "edgeweave_epd154g.elf").write_bytes(ELF)
        meta = self.publish(img)
        sym = meta["symbols"]
        self.assertEqual((sym["state"], sym["sha256"], sym["size"]), ("stored", SHA, len(ELF)))
        fw = self.td / "state" / "firmware"
        self.assertEqual((fw / "symbols" / (SHA + ".elf")).read_bytes(), ELF)
        m = json.loads((fw / "symbols" / (SHA + ".json")).read_text())
        self.assertEqual((m["board"], m["version"], m["size"]), (EPD_BOARD, "v9", len(ELF)))
        self.assertTrue((fw / ("latest-%s.json" % EPD_BOARD)).exists())
        self.assertEqual(crashdecode.find_elf(fw, APP), fw / "symbols" / (SHA + ".elf"))            # what the Hub looks up by the device's app= prefix
        self.assertEqual(self.publish(img)["symbols"]["state"], "exists")                          # the same build twice: one file

    def test_an_elf_given_with_elf_is_kept_when_it_matches(self):
        img = self.image()
        other = self.td / "elsewhere.elf"
        other.write_bytes(ELF)
        self.assertEqual(self.publish(img, elf=str(other))["symbols"]["state"], "stored")

    def test_no_elf_only_warns_and_the_announcement_still_goes_out(self):
        from cli import device
        meta = self.publish(self.image())
        self.assertEqual(meta["symbols"]["state"], "missing")
        self.assertTrue((self.td / "state" / "firmware" / ("latest-%s.json" % EPD_BOARD)).exists())
        self.assertFalse((self.td / "state" / "firmware" / "symbols").exists())
        self.assertIn("注意：沒有保存符號檔", device.symbols_text(meta["symbols"]))
        self.assertIn("解不出函式與行號", device.symbols_text(meta["symbols"]))

    def test_an_elf_of_another_build_is_not_kept_but_the_announcement_still_goes_out(self):
        from cli import device
        img = self.image()
        (self.build / "edgeweave_epd154g.elf").write_bytes(ELF + b"the next build overwrote it")
        meta = self.publish(img)
        self.assertEqual(meta["symbols"]["state"], "mismatch")
        self.assertIn("不是這個映像的建置產物", meta["symbols"]["reason"])
        self.assertFalse(list((self.td / "state" / "firmware" / "symbols").glob("*")) if (self.td / "state" / "firmware" / "symbols").exists() else [])
        self.assertTrue((self.td / "state" / "firmware" / ("latest-%s.json" % EPD_BOARD)).exists())
        self.assertIn("注意", device.symbols_text(meta["symbols"]))

    def test_an_image_that_does_not_record_its_elf_sha_cannot_be_checked_so_nothing_is_kept(self):
        img = self.build / "edgeweave_epd154g.bin"
        blank = bytearray(fake_app_image("edgeweave_epd154g", "v9", 5000))
        blank[176:208] = bytes(32)                                                                 # no app_elf_sha256 in it
        img.write_bytes(bytes(blank))
        (self.build / "edgeweave_epd154g.elf").write_bytes(ELF)
        self.assertEqual(self.publish(img)["symbols"]["state"], "unchecked")

    def test_only_the_newest_few_per_board_are_kept_and_other_boards_are_not_touched(self):
        fw = self.td / "fw"
        other = store(fw, b"another board " * 100, board="other-board", version="v1", at=1.0)
        shas = []
        for i in range(crashdecode.SYMBOLS_KEEP + 2):
            r = store(fw, ELF + bytes([i]) * 10, version="v%d" % i, at=100.0 + i)
            shas.append(r["sha256"])
        left = sorted(p.stem for p in (fw / "symbols").glob("*.elf"))
        self.assertEqual(sorted(shas[-crashdecode.SYMBOLS_KEEP:] + [other["sha256"]]), left)
        self.assertEqual(sorted(p.stem for p in (fw / "symbols").glob("*.json")), left)          # the notes go with the files


class GithubReleaseSymbols(unittest.TestCase):
    def runner(self, assets, files):
        release = json.dumps({"tag_name": "v0.2.31", "assets": [{"name": n, "size": len(files[n])} for n in assets]})

        def run_(args):
            if args[0] == "api":
                return release
            return files[args[2]]
        return run_

    def test_an_elf_asset_of_the_release_is_fetched_and_kept_and_a_release_without_one_only_says_so(self):
        self.addCleanup(msg.reset, msg.use("zh-TW"))
        from hub.molt_release import publish_from_github
        image = fake_app_image("edgeweave_epd154g", "v0.2.31", 3000, elf_sha=SHA)
        files = {"edgeweave_epd154g.bin": image, "edgeweave_epd154g.elf": ELF}
        td = tmpdir(self)
        meta = publish_from_github("o/r", td, EPD_BOARD, runner=self.runner(list(files), files))
        self.assertEqual(meta["symbols"]["state"], "stored")
        self.assertEqual((td / "firmware" / "symbols" / (SHA + ".elf")).read_bytes(), ELF)
        td2 = tmpdir(self)
        meta = publish_from_github("o/r", td2, EPD_BOARD, runner=self.runner(["edgeweave_epd154g.bin"], files))
        self.assertEqual(meta["symbols"]["state"], "missing")
        self.assertIn("沒有 .elf 資產", meta["symbols"]["reason"])
        self.assertTrue((td2 / "firmware" / ("latest-%s.json" % EPD_BOARD)).exists())             # the announcement went out anyway
        td3 = tmpdir(self)
        files["edgeweave_epd154g.elf"] = ELF + b"x"                                               # an asset of another build
        meta = publish_from_github("o/r", td3, EPD_BOARD, runner=self.runner(list(files), files))
        self.assertEqual(meta["symbols"]["state"], "mismatch")


class Decode(unittest.TestCase):
    def setUp(self):
        self.td = tmpdir(self)
        self.fw = self.td / "firmware"
        self.tool = fake_addr2line(self.td, TABLE)

    def test_pc_and_backtrace_become_function_file_and_line(self):
        store(self.fw)
        d = crashdecode.decode_panic(self.fw, LINES, tool=str(self.tool))
        self.assertEqual((d["state"], d["elf"], d["app"]), ("ok", SHA, APP))
        self.assertEqual([(f["addr"], f["func"], f["line"], f["inlined"]) for f in d["frames"]],
                         [("0x40383871", "ble_gatts_register_svcs", 1723, False), ("0x40383805", "ew_ble_gatt_add", 331, False),
                          ("0x4038b7da", "inl_helper", 10, True), ("0x4038b7da", "caller_fn", 55, False)])           # inlined frames come first, " (discriminator 3)" is cut
        self.assertTrue(d["frames"][0]["file"].endswith("/ble_gatts.c"))
        call = json.loads((self.td / "addr2line.calls").read_text().splitlines()[0])
        self.assertEqual(call[call.index("-e") + 1], str(self.fw / "symbols" / (SHA + ".elf")))
        self.assertEqual(call[call.index("-e") + 2:], ["0x40383871", "0x40383805", "0x4038b7da"])                  # pc once, then the backtrace

    def test_the_crashed_image_has_no_elf(self):
        d = crashdecode.decode_panic(self.fw, LINES, tool=str(self.tool))
        self.assertEqual((d["state"], d["frames"]), ("no_elf", []))
        self.assertIn("app=%s" % APP, d["reason"])
        self.assertEqual(d["addrs"], ["0x40383871", "0x40383805", "0x4038b7da"])                                   # the raw addresses stay
        self.assertFalse((self.td / "addr2line.calls").exists())

    def test_an_elf_whose_content_is_not_what_its_name_says_is_not_used(self):
        store(self.fw)
        (self.fw / "symbols" / (SHA + ".elf")).write_bytes(ELF + b"damaged")
        d = crashdecode.decode_panic(self.fw, LINES, tool=str(self.tool))
        self.assertEqual(d["state"], "sha_mismatch")
        self.assertIn("不符", d["reason"])
        self.assertFalse((self.td / "addr2line.calls").exists())

    def test_a_summary_without_an_app_sha_or_without_addresses_says_why(self):
        store(self.fw)
        no_app = [LINES[0].replace(" app=%s" % APP, ""), LINES[1]]
        self.assertEqual(crashdecode.decode_panic(self.fw, no_app, tool=str(self.tool))["state"], "no_app")
        self.assertEqual(crashdecode.decode_panic(self.fw, ["task=ui cause=28 LoadProhibited pc=0x00000000 app=%s" % APP], tool=str(self.tool))["state"], "no_addr")

    def test_without_the_tool_the_reason_says_so(self):
        store(self.fw)
        with mock.patch.object(crashdecode, "find_addr2line", return_value=None):
            d = crashdecode.decode_panic(self.fw, LINES)
        self.assertEqual((d["state"], d["frames"], len(d["addrs"])), ("no_tool", [], 3))
        self.assertIn(crashdecode.TOOL, d["reason"])

    def test_the_tool_is_found_by_setting_then_path_then_the_idf_tools_folder(self):
        nothing = {"PATH": "", "IDF_TOOLS_PATH": str(self.td / "none")}
        self.assertIsNone(crashdecode.find_addr2line(env=nothing))
        self.assertEqual(crashdecode.find_addr2line(env={"PATH": str(self.td)}), str(self.tool))
        tools = self.td / "idf" / "tools" / "xtensa-esp-elf" / "esp-9" / "xtensa-esp-elf" / "bin"
        tools.mkdir(parents=True)
        shutil.copy(self.tool, tools / crashdecode.TOOL)
        self.assertEqual(crashdecode.find_addr2line(env={"PATH": "", "IDF_TOOLS_PATH": str(self.td / "idf")}), str(tools / crashdecode.TOOL))
        self.assertEqual(crashdecode.find_addr2line(configured=str(self.tool), env={"PATH": ""}), str(self.tool))
        self.assertIsNone(crashdecode.find_addr2line(configured=str(self.td / "nope"), env={"PATH": str(self.td)}), "a wrong setting is not silently replaced")

    def test_a_tool_that_fails_leaves_the_raw_addresses_and_the_reason(self):
        store(self.fw)
        bad = self.td / "bad"
        bad.write_text("#!/bin/sh\necho boom >&2\nexit 3\n")
        bad.chmod(0o755)
        d = crashdecode.decode_panic(self.fw, LINES, tool=str(bad))
        self.assertEqual((d["state"], d["frames"]), ("failed", []))
        self.assertIn("boom", d["reason"])
        self.assertEqual(len(d["addrs"]), 3)

    def test_the_summary_parser_reads_the_device_format_and_the_old_log_format(self):
        p = crashdecode.parse_panic(LINES)
        self.assertEqual((p["task"], p["cause"], p["cause_name"], p["pc"], p["app"]), ("nimble_host", 0, "IllegalInstruction", "0x40383871", APP))
        old = crashdecode.parse_panic(["W (812) lastpanic: " + LINES[0], "W (815) lastpanic: bt 0x4200ab12 0x42001234 (corrupted)"])
        self.assertEqual((old["task"], old["bt"], old["corrupted"]), ("nimble_host", ["0x4200ab12", "0x42001234"], True))
        self.assertEqual(crashdecode.parse_panic(["bt (none)"])["bt"], [])


def wait_for(pred, seconds=10.0):
    async def go():
        for _ in range(int(seconds / 0.05)):
            if pred():
                return True
            await asyncio.sleep(0.05)
        return False
    return go()


class HubDecodesWhenItStoresTheCrash(unittest.TestCase):
    """真的 Hub（nodehealth）＋ 假裝置：節點交出當機摘要，Hub 存好、ack、解碼，解碼結果在同一筆 resets 紀錄裡。"""

    def setUp(self):
        self.td = tmpdir(self)

    def crash(self, name, tool, lines=LINES, before_connect=None):
        async def go():
            hub = Hub("tok")
            await hub.start()
            nh = nodehealth.NodeHealth(hub, self.td, addr2line=str(tool))
            n = FakeDevice("waveshare-esp32-s3-epaper-1.54g", name, "tok")
            n.crash = {"id": 4242, "lines": lines, "same_image": False}
            n.boot_info = {"reset": "panic", "boot": 4}
            try:
                await n.connect("127.0.0.1", hub.port, wake="timer")
                self.assertTrue(await wait_for(lambda: n.crash is None), "ack_crash never came")
                await asyncio.wait_for(nh.idle(), 20)
            finally:
                await n.close()
                await hub.stop()
        asyncio.run(asyncio.wait_for(go(), 40))
        return nodehealth.read_resets(self.td, name)

    def test_the_record_carries_the_decoded_frames(self):
        store(self.td / "firmware")
        rows = self.crash("crashy", fake_addr2line(self.td, TABLE))
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["panic"], LINES)                                                  # the raw evidence is still there
        self.assertEqual(rows[0]["decoded"]["state"], "ok")
        self.assertEqual([f["func"] for f in rows[0]["decoded"]["frames"]][:2], ["ble_gatts_register_svcs", "ew_ble_gatt_add"])
        self.assertTrue(rows[0]["panic_acked"])

    def test_without_the_elf_the_record_keeps_the_raw_addresses_and_says_why(self):
        rows = self.crash("noelf", fake_addr2line(self.td, TABLE))
        self.assertEqual(rows[0]["panic"], LINES)
        self.assertEqual(rows[0]["decoded"]["state"], "no_elf")
        self.assertIn(APP, rows[0]["decoded"]["reason"])

    def test_a_slow_decode_does_not_hold_up_the_hubs_event_loop(self):
        store(self.td / "firmware")
        slow = fake_addr2line(self.td, TABLE, delay=1.2)
        ticks = []

        async def go():
            hub = Hub("tok")
            await hub.start()
            nh = nodehealth.NodeHealth(hub, self.td, addr2line=str(slow))
            n = FakeDevice("waveshare-esp32-s3-epaper-1.54g", "slow", "tok")
            n.crash = {"id": 7, "lines": LINES, "same_image": False}
            n.boot_info = {"reset": "panic", "boot": 4}

            async def ticker():
                while True:
                    await asyncio.sleep(0.05)
                    ticks.append(time.monotonic())
            t = asyncio.ensure_future(ticker())
            try:
                await n.connect("127.0.0.1", hub.port, wake="timer")
                self.assertTrue(await wait_for(lambda: (self.td / "addr2line.calls").exists(), 10), "the tool never ran")
                mark = len(ticks)
                await asyncio.wait_for(nh.idle(), 20)
                during = len(ticks) - mark
            finally:
                t.cancel()
                await n.close()
                await hub.stop()
            return during
        during = asyncio.run(asyncio.wait_for(go(), 40))
        self.assertGreaterEqual(during, 15, "the loop ticked only %d times during a 1.2 s decode" % during)          # ~24 expected; a blocked loop gives 0–1
        self.assertEqual(nodehealth.read_resets(self.td, "slow")[0]["decoded"]["state"], "ok")


def resets_row(key="boot-4/e1", at=None, **kw):
    row = {"at": at if at is not None else time.time(), "node": NODE, "key": key, "reset": "panic", "boot": 4, "version": "v0.2.26", "slot": "ota_0", "log": [],
           "panic": LINES, "panic_source": "device", "crash_id": 1, "crash_same_image": False, "panic_acked": True}
    row.update(kw)
    return row


def write_resets(state, *rows, node=NODE):
    p = state / "nodes" / node / "resets.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))


class RejectedIsTiedToTheCrash(unittest.TestCase):
    """推完（rebooting）之後裝置回來跑的是舊版＝被退回；那段時間該節點的異常重開機紀錄用 key 連上，沒有就明說沒有。"""

    class Rolls(Fake):
        async def call(self, node_id, cap, method, args=None, timeout=None):
            r = await super().call(node_id, cap, method, args, timeout)
            if method == "status":
                r["rejected"] = True
            return r

    def pushed(self, td, rows=()):
        data = fake_app_image(size=3000)
        fake = self.Rolls(len(data), cur="v0.2.26")
        hub, mgr, nid = setup(td, fake, data, version="v0.2.31")
        run(mgr.maybe_update(nid, NODE))
        self.assertEqual(status(td)["state"], "rebooting")
        pushed_at = status(td)["at"]
        return hub, mgr, nid, pushed_at

    def test_a_crash_record_from_that_time_is_referenced_by_key_not_copied(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            hub, mgr, nid, t0 = self.pushed(td)
            write_resets(Path(td), resets_row("boot-4/e1", at=t0 + 20))
            run(mgr.maybe_update(nid, NODE))
            st = status(td)
            self.assertEqual((st["state"], st["to"], st["crash_keys"], st["pushed_at"]), ("rejected", "v0.2.31", ["boot-4/e1"], t0), st)
            self.assertNotIn("panic", st)                                                           # a reference, not a second copy of the evidence

    def test_no_crash_record_is_written_as_an_empty_list(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            hub, mgr, nid, t0 = self.pushed(td)
            write_resets(Path(td), resets_row("old", at=t0 - 3600), resets_row("same", at=t0 + 5, crash_same_image=True))      # before the push; a crash of the running image
            run(mgr.maybe_update(nid, NODE))
            self.assertEqual(status(td)["crash_keys"], [])

    def test_a_record_that_is_stored_after_the_rejection_is_linked_through_the_hook(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            hub, mgr, nid, t0 = self.pushed(td)
            run(mgr.maybe_update(nid, NODE))
            self.assertEqual(status(td)["crash_keys"], [])
            write_resets(Path(td), resets_row("boot-4/late", at=time.time()))
            for hook in hub.crash_hooks:
                hook(NODE, {})
            self.assertEqual(status(td)["crash_keys"], ["boot-4/late"])
            self.assertEqual(status(td)["state"], "rejected")
            write_resets(Path(td), resets_row("boot-4/late", at=time.time()), resets_row("much-later", at=time.time() + 5 * 3600))
            for hook in hub.crash_hooks:
                hook(NODE, {})
            self.assertEqual(status(td)["crash_keys"], ["boot-4/late"], "a crash days later is not this update's evidence")

    def test_the_real_hub_links_the_record_nodehealth_stores_and_decodes_it(self):
        td = tmpdir(self)
        store(td / "firmware")
        tool = fake_addr2line(td, TABLE)
        (td / "firmware").mkdir(exist_ok=True)
        now = time.time()
        (td / "firmware" / "ota-status-crashy.json").write_text(json.dumps(
            {"node": "crashy", "board": EPD_BOARD, "state": "rejected", "at": now, "pushed_at": now - 30, "from": "v0.2.26", "to": "v0.2.31", "crash_keys": []}))

        async def go():
            hub = Hub("tok")
            await hub.start()
            mgr = FirmwareManager(hub, td / "firmware", poll_s=0, state_dir=td)
            nh = nodehealth.NodeHealth(hub, td, addr2line=str(tool))
            n = FakeDevice("waveshare-esp32-s3-epaper-1.54g", "crashy", "tok")
            n.crash = {"id": 9, "lines": LINES, "same_image": False}
            n.boot_info = {"reset": "panic", "boot": 4}
            try:
                await n.connect("127.0.0.1", hub.port, wake="timer")
                self.assertTrue(await wait_for(lambda: n.crash is None))
                await asyncio.wait_for(nh.idle(), 20)
            finally:
                await n.close()
                await hub.stop()
        asyncio.run(asyncio.wait_for(go(), 40))
        row = nodehealth.read_resets(td, "crashy")[0]
        self.assertEqual(json.loads((td / "firmware" / "ota-status-crashy.json").read_text())["crash_keys"], [row["key"]])
        self.assertEqual(row["decoded"]["state"], "ok")


class PlainWords(unittest.TestCase):
    """`weave device ota status` 與 `weave device health` 的白話結論（真的跑 bin/weave）。"""

    def setUp(self):
        self.td = tmpdir(self)
        self.fw = self.td / "firmware"
        store(self.fw)
        now = time.time()
        self.row = resets_row("boot-12/e04fb47ec", at=now, decoded=crashdecode.decode_panic(self.fw, LINES, tool=str(fake_addr2line(self.td, TABLE))))
        from tests.support_fw import publish_latest
        publish_latest(self.fw, fake_app_image(size=3000), "v0.2.31", board=EPD_BOARD)
        self.status = {"node": NODE, "board": EPD_BOARD, "state": "rejected", "at": now, "pushed_at": now - 60, "version": "v0.2.26", "from": "v0.2.26", "to": "v0.2.31",
                       "device_rejected": True, "crash_keys": ["boot-12/e04fb47ec"]}

    def write(self, rows, st=None):
        write_resets(self.td, *rows)
        (self.fw / ("ota-status-%s.json" % NODE)).write_text(json.dumps(st or self.status))

    def weave(self, *args):
        env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "EDGEWEAVE_LANG": "zh-TW", "HOME": str(self.td)}
        r = subprocess.run([sys.executable, str(ROOT / "bin" / "weave"), *args], capture_output=True, text=True, env=env, cwd=ROOT, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def test_ota_status_says_in_one_sentence_why_the_version_failed_to_boot(self):
        self.write([self.row])
        code, out, err = self.weave("device", "ota", "status", "--state-dir", str(self.td))
        self.assertEqual(code, 0, out + err)
        self.assertIn("v0.2.31 開機失敗：nimble_host 當機（執行了不合法的指令，IllegalInstruction），%s" % SENTENCE_FRAMES, out)
        self.assertIn("證據：boot-12/e04fb47ec", out)

    def test_ota_status_json_carries_the_whole_evidence(self):
        self.write([self.row])
        code, out, err = self.weave("--json", "device", "ota", "status", "--state-dir", str(self.td))
        self.assertEqual(code, 0, out + err)
        n = json.loads(out)["nodes"][0]
        ev = n["evidence"]
        self.assertEqual((ev["version"], ev["keys"]), ("v0.2.31", ["boot-12/e04fb47ec"]))
        self.assertEqual(ev["crashes"][0]["decoded"]["state"], "ok")
        self.assertEqual(ev["crashes"][0]["panic"], LINES)
        self.assertIn("開機失敗", ev["sentence"])

    def test_ota_status_without_a_crash_record_says_what_it_may_have_been(self):
        self.write([], dict(self.status, crash_keys=[]))
        code, out, err = self.weave("device", "ota", "status", "--state-dir", str(self.td))
        self.assertIn("v0.2.31 開機失敗：沒有當機紀錄（可能是連不上主機、看門狗或斷電）", out)
        self.assertNotIn("證據：", out)

    def test_an_undecoded_record_still_names_the_task_and_the_reason(self):
        row = dict(self.row, decoded={"state": "no_elf", "reason": "沒有 app=%s 的 ELF（那一版公告時沒有存符號檔，或已被清掉）" % APP, "frames": [], "addrs": []})
        self.write([row])
        code, out, err = self.weave("device", "ota", "status", "--state-dir", str(self.td))
        self.assertIn("v0.2.31 開機失敗：nimble_host 當機（執行了不合法的指令，IllegalInstruction），pc=0x40383871（沒有解碼：沒有 app=%s 的 ELF（那一版公告時沒有存符號檔，或已被清掉））" % APP, out)

    def test_an_abort_is_called_an_abort_and_its_handler_frames_are_not_the_story(self):
        """metalio-1 v0.2.31（真的 ELF 解出來的）：panic_abort ← esp_system_abort ← __assert_func ← bt_osi_mem_malloc ← ble_gatts_start …；原因在 assert 的呼叫者。"""
        from cli import health
        frames = [dict(addr="0x40383871", func="panic_abort", file="/idf/panic.c", line=477, inlined=False),
                  dict(addr="0x40383805", func="esp_system_abort", file="/idf/esp_system_chip.c", line=87, inlined=False),
                  dict(addr="0x4038b7da", func="__assert_func", file="/idf/assert.c", line=39, inlined=False),
                  dict(addr="0x403773f5", func="bt_osi_mem_malloc", file="/idf/bt_osi_mem.c", line=40, inlined=False),
                  dict(addr="0x4205c4a7", func="ble_gatts_start", file="/idf/ble_gatts.c", line=1723, inlined=False),
                  dict(addr="0x420571ef", func="host_task", file="/proj/main/ew_ble_gatt.cpp", line=331, inlined=False)]
        entry = dict(self.row, decoded={"state": "ok", "frames": frames})
        self.assertEqual(health.what_crashed(entry), "nimble_host 當機（abort 或 assert 失敗，IllegalInstruction），bt_osi_mem.c:40 ← ble_gatts.c:1723 ← ew_ble_gatt.cpp:331")

    def test_the_other_verdicts_do_not_grow_an_evidence_line(self):
        self.write([self.row], dict(self.status, state="up_to_date", version="v0.2.31"))
        code, out, err = self.weave("--json", "device", "ota", "status", "--state-dir", str(self.td))
        self.assertNotIn("evidence", json.loads(out)["nodes"][0])

    def test_health_shows_the_conclusion_and_the_decoded_frames(self):
        from cli import health
        from tests.test_timeline import Fixture, at
        from tests.test_node_health import wake
        fx = Fixture()
        self.addCleanup(fx.cleanup)
        fx.trace("09:59:00", wake(at("10:00:00"), 11) + wake(at("10:05:00"), 12, "panic"))
        write_resets(fx.dir, dict(self.row, at=at("10:05:00"), boot=12, node="metalio-1"), node="metalio-1")
        (fx.dir / "firmware").mkdir(exist_ok=True)
        (fx.dir / "firmware" / "ota-status-metalio-1.json").write_text(json.dumps(dict(self.status, node="metalio-1")))
        r = health.build(fx.dir, "metalio-1", at("09:00:00"), now=at("23:59:59"))
        text = "\n".join(health.render(r))
        self.assertIn("結論：v0.2.31 開機失敗：nimble_host 當機（執行了不合法的指令，IllegalInstruction），%s" % SENTENCE_FRAMES, text)
        self.assertIn("0x40383871  ble_gatts_register_svcs ble_gatts.c:1723", text)
        self.assertNotIn("解讀：用那個版本建置時留下的 ELF", text)                                    # decoded: no need to explain how to do it by hand
        self.assertEqual(health.as_json(r)["last_abnormal"]["decoded"]["state"], "ok")
        json.dumps(health.as_json(r))

    def test_health_without_a_rejection_calls_it_a_crash_not_a_failed_update(self):
        from cli import health
        from tests.test_timeline import Fixture, at
        from tests.test_node_health import wake
        fx = Fixture()
        self.addCleanup(fx.cleanup)
        fx.trace("09:59:00", wake(at("10:00:00"), 11) + wake(at("10:05:00"), 12, "panic"))
        write_resets(fx.dir, dict(self.row, at=at("10:05:00"), boot=12, crash_same_image=True, node="metalio-1"), node="metalio-1")
        text = "\n".join(health.render(health.build(fx.dir, "metalio-1", at("09:00:00"), now=at("23:59:59"))))
        self.assertIn("結論：當機：nimble_host 當機", text)
        self.assertNotIn("開機失敗", text)


if __name__ == "__main__":
    unittest.main()
