"""M7 OTA 演練工具（SPEC-METALIO §4.4、計畫 Wave2 Task 5）：壞映像產生器、--drill 公告規則、救援映像、sys.firmware.rescue。

這裡驗的是主機上能驗的部分：映像工具的位元組、公告的拒絕條件、救援映像的建置規則與大小上限、C 節點收到 rescue 之後的順序
（先回覆，才切 factory，才重開機）、Hub 對演練版號的推送（只推一次）。真機演練（四個情境）由主控者照 docs/metalio-ota-drill.md 做。
"""
import asyncio
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from cli import device
from hub.firmware import FirmwareManager
from hub.hub import Hub
from hub.molt_release import app_image_info
from tests.support import ROOT
from tests.support_env import TOKEN
from tests.support_fw import FwNode, fake_app_image

TOOL = ROOT / "tools" / "ota_drill.py"
MAIN = ROOT / "firmware" / "idf" / "metalio" / "main"
BOARD = "metalio-e-ink4"


def load_tool():
    spec = importlib.util.spec_from_file_location("ota_drill", TOOL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ota_drill"] = mod
    spec.loader.exec_module(mod)
    return mod


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


def good_image():
    return fake_app_image("edgeweave_metalio", "v0.2.4", 60000)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="edgeweave-drill-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)


class DrillImages(Tmp):
    def test_corrupt_image_differs_and_sha_matches_new_bytes(self):
        t = load_tool()
        good = good_image()
        bad, meta = t.corrupt(good)
        self.assertNotEqual(bad, good)
        self.assertEqual(len(bad), len(good))                                    # 只翻位元，不改長度
        self.assertEqual(bad[:112], good[:112])                                  # 頭（含描述符）不動：Molt 判頭會放行，要等到 finish 的驗證才拒絕
        self.assertEqual(meta["sha256"], hashlib.sha256(bad).hexdigest())        # 全檔 sha256 照新的位元組重算：節點端的全檔檢查會過，壞要靠映像自己的檢查揪出
        self.assertNotEqual(meta["sha256"], hashlib.sha256(good).hexdigest())
        self.assertEqual(meta["kind"], "corrupt")
        self.assertEqual(meta["size"], len(bad))

    def test_wrong_project_changes_only_the_descriptor(self):
        t = load_tool()
        good = good_image()
        bad, meta = t.wrong_project(good)
        self.assertEqual(len(bad), len(good))
        diff = [i for i in range(len(good)) if good[i] != bad[i]]
        self.assertTrue(diff)
        self.assertTrue(all(80 <= i < 112 for i in diff), "只能動專案名那 32 個位元組：%s" % diff[:5])
        self.assertEqual(app_image_info(good)[0], "edgeweave_metalio")
        self.assertNotEqual(app_image_info(bad)[0], "edgeweave_metalio")
        self.assertEqual(app_image_info(bad)[1], "v0.2.4")                       # 版本不動
        self.assertEqual(meta["kind"], "wrong-project")

    def test_truncated_is_shorter(self):
        t = load_tool()
        good = good_image()
        bad, meta = t.truncated(good)
        self.assertLess(len(bad), len(good))
        self.assertEqual(bad, good[:len(bad)])                                   # 只是尾巴沒了
        self.assertGreater(len(bad), 112)                                        # 頭還在：要靠大小或驗證揪出，不是靠判頭
        self.assertEqual(meta["size"], len(bad))                                 # 宣告的大小照實
        self.assertEqual(meta["sha256"], hashlib.sha256(bad).hexdigest())

    def test_cli_writes_the_image_and_a_sidecar_and_never_overwrites_the_source(self):
        src = self.dir / "good.bin"
        src.write_bytes(good_image())
        out = self.dir / "bad.bin"
        r = subprocess.run([sys.executable, str(TOOL), "corrupt", str(src), "--out", str(out)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(out.read_bytes(), src.read_bytes())
        side = json.loads(Path(str(out) + ".drill.json").read_text())
        self.assertEqual((side["drill"], side["kind"]), (True, "corrupt"))
        r = subprocess.run([sys.executable, str(TOOL), "corrupt", str(src), "--out", str(src)], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)                                     # 輸出不能是來源
        self.assertEqual(src.read_bytes(), good_image())


class DrillPublish(Tmp):
    def drill_image(self, kind="corrupt"):
        t = load_tool()
        src = self.dir / "good.bin"
        src.write_bytes(good_image())
        out = self.dir / ("%s.bin" % kind)
        t.write_drill_image(kind, src, out)
        return out

    def test_publish_refuses_drill_image_without_flag(self):
        out = self.drill_image()
        with self.assertRaises(device.DeviceError) as cm:
            device.ota_publish(str(out), "v9.9.9", str(self.dir / "state"), "metalio")
        self.assertIn("--drill", str(cm.exception))
        self.assertFalse((self.dir / "state" / "firmware").exists() and list((self.dir / "state" / "firmware").glob("latest-*.json")))

    def test_drill_flag_requires_drill_version_prefix(self):
        out = self.drill_image()
        for bad in ("v0.2.5", "0.2.5", "drill", "Drill-1", "xdrill-1"):
            with self.assertRaises(device.DeviceError, msg=bad) as cm:
                device.ota_publish(str(out), bad, str(self.dir / "state"), "metalio", drill=True)
            self.assertIn("drill-", str(cm.exception))
        meta = device.ota_publish(str(out), "drill-bad-1", str(self.dir / "state"), "metalio", drill=True)
        self.assertEqual(meta["version"], "drill-bad-1")
        self.assertTrue(meta["drill"])                                           # 公告檔標出這是演練版：Hub 看這個欄位才會推
        latest = json.loads((self.dir / "state" / "firmware" / ("latest-%s.json" % BOARD)).read_text())
        self.assertTrue(latest["drill"])

    def test_drill_version_cannot_be_published_as_a_release(self):
        good = self.dir / "good.bin"
        good.write_bytes(good_image())
        with self.assertRaises(device.DeviceError) as cm:
            device.ota_publish(str(good), "drill-x-1", str(self.dir / "state"), "metalio")
        self.assertIn("--drill", str(cm.exception))

    def test_wrong_project_image_passes_only_with_drill(self):
        out = self.drill_image("wrong-project")
        with self.assertRaises(device.DeviceError):
            device.ota_publish(str(out), "drill-wp-1", str(self.dir / "state"), "metalio")
        meta = device.ota_publish(str(out), "drill-wp-1", str(self.dir / "state"), "metalio", drill=True)
        self.assertNotEqual(app_image_info((self.dir / "state" / "firmware" / meta["file"]).read_bytes())[0], "edgeweave_metalio")

    def test_a_normal_release_is_not_marked_as_a_drill(self):
        good = self.dir / "good.bin"
        good.write_bytes(good_image())
        meta = device.ota_publish(str(good), "v0.2.5", str(self.dir / "state"), "metalio")
        self.assertNotIn("drill", meta)
        # 正式公告仍看專案名（映像是別的專案就拒絕）
        other = self.dir / "other.bin"
        other.write_bytes(fake_app_image("edgeweave_other", "v1", 5000))
        with self.assertRaises(device.DeviceError):
            device.ota_publish(str(other), "v0.2.6", str(self.dir / "state"), "metalio")

    def test_a_build_with_sdk_opts_or_the_rescue_image_is_not_a_release_even_by_path(self):
        # 帶 sdk_opts 的建置（例如 EW_DRILL_PANIC_AT_BOOT）：從映像旁邊的 build-info.json 認出來，正式公告拒絕、--drill 才行
        bdir = self.dir / "b"
        bdir.mkdir()
        img = bdir / "edgeweave_metalio.bin"
        data = good_image()
        img.write_bytes(data)
        info = {"values": "real", "fw_version": "drill-panic-1", "sdk_opts": ["CONFIG_EW_DRILL_PANIC_AT_BOOT=y"],
                "app_sha256": hashlib.sha256(data).hexdigest()}
        (bdir / "build-info.json").write_text(json.dumps(info))
        with self.assertRaises(device.DeviceError) as cm:
            device.ota_publish(str(img), "v0.2.9", str(self.dir / "state"), "metalio")
        self.assertIn("--sdk-opt", str(cm.exception))
        device.ota_publish(str(img), "drill-panic-1", str(self.dir / "state"), "metalio", drill=True)
        # 救援映像（role: rescue）永遠不能公告成 OTA 更新，連 --drill 也不行
        info.update(role="rescue", sdk_opts=["CONFIG_EW_RESCUE_IMAGE=y"])
        (bdir / "build-info.json").write_text(json.dumps(info))
        for drill, ver in ((False, "v0.2.9"), (True, "drill-r-1")):
            with self.assertRaises(device.DeviceError) as cm:
                device.ota_publish(str(img), ver, str(self.dir / "state"), "metalio", drill=drill)
            self.assertIn("救援", str(cm.exception))


class PublishVersionMatchesImage(Tmp):
    """公告的版號必須等於映像自己燒進去的版號（build-info.json 的 fw_version）；否則裝置重開機後回報的是別的版號，Hub 之後不會再推（2026-11-24）。"""

    def built(self, fw_version, **extra):
        """假造一次真值建置：build/fw/idf-metalio/ 底下的映像＋build-info.json（device.build_dir 指到暫存目錄）。"""
        bdir = self.dir / "repo" / "build" / "fw" / "idf-metalio"
        bdir.mkdir(parents=True)
        data = good_image()
        img = bdir / "edgeweave_metalio.bin"
        img.write_bytes(data)
        info = {"values": "real", "fw_version": fw_version, "app_sha256": hashlib.sha256(data).hexdigest()}
        info.update(extra)
        (bdir / "build-info.json").write_text(json.dumps(info))
        orig = device.build_dir
        device.build_dir = lambda key, rescue=False: bdir
        self.addCleanup(setattr, device, "build_dir", orig)
        return img

    def publish(self, img, version, **kw):
        return device.ota_publish(str(img) if img else None, version, str(self.dir / "state"), "metalio", **kw)

    def test_mismatched_version_is_refused_and_says_how_to_rebuild(self):
        img = self.built("v0.2.7")
        for image in (None, img):
            with self.assertRaises(device.DeviceError) as cm:
                self.publish(image, "v0.2.8")
            msg = str(cm.exception)
            self.assertIn("v0.2.7", msg)
            self.assertIn("bin/weave device build metalio --fw-version", msg)
        self.assertFalse(list((self.dir / "state").glob("firmware/latest-*.json")))

    def test_matching_version_passes(self):
        img = self.built("v0.2.8")
        self.assertEqual(self.publish(None, "v0.2.8")["version"], "v0.2.8")
        self.assertEqual(self.publish(img, "v0.2.8")["version"], "v0.2.8")

    def test_omitting_version_uses_the_builds_version(self):
        img = self.built("v0.2.8")
        self.assertEqual(self.publish(None, None)["version"], "v0.2.8")
        self.assertEqual(self.publish(img, None)["version"], "v0.2.8")

    def test_git_or_unknown_version_is_refused_for_a_normal_publish(self):
        img = self.built("git-d227721")
        for ver in (None, "git-d227721"):
            with self.assertRaises(device.DeviceError) as cm:
                self.publish(None, ver)
            self.assertIn("無法再用 OTA", str(cm.exception))
            self.assertIn("--fw-version", str(cm.exception))
        with self.assertRaises(device.DeviceError) as cm:
            self.publish(img, "unknown")                      # 明確版號也不准是非正式版號
        self.assertIn("--fw-version", str(cm.exception))

    def test_an_image_by_path_with_no_build_info_still_publishes_with_an_explicit_release_version(self):
        loose = self.dir / "loose.bin"
        loose.write_bytes(good_image())
        self.assertEqual(self.publish(loose, "v1.2.3")["version"], "v1.2.3")
        with self.assertRaises(device.DeviceError):
            self.publish(loose, "git-abc1234")

    def test_drill_versions_keep_their_own_rules(self):
        self.built("drill-panic-1", sdk_opts=[])
        self.assertEqual(self.publish(None, None, drill=True)["version"], "drill-panic-1")


class DrillHubPush(Tmp):
    """Hub 的版本規則只推「明確比較新」的版號；演練版號（drill-…）解析不出來，所以公告檔標了 drill 才推：版號不同就推，同一節點同一版號只推一次。"""

    class Fake:
        def __init__(self, version="v0.2.4"):
            self.version, self.calls = version, []

        async def call(self, node_id, cap, method, args=None, timeout=None):
            self.calls.append(method)
            if method == "status":
                return {"version": self.version, "slot": "ota_0", "pending": False}
            if method == "begin":
                self.total = args["size"]
                self.got = 0
                return {"ok": True, "received": 0}
            if method == "chunk":
                self.got += len(args["data"])
                return {"ok": True, "received": self.got}
            return {"ok": True}

    def manager(self, fake):
        from types import SimpleNamespace
        hub = Hub(TOKEN)
        mgr = FirmwareManager(hub, self.dir / "fw", chunk=4000, max_retries=1)
        mgr.caller = fake
        hub.registry[5] = SimpleNamespace(
            ep=SimpleNamespace(session=SimpleNamespace(peer_max_rx=506)), board=BOARD,
            caps=[{"kind": "sys.firmware", "id": "fw", "methods": ["status", "begin", "chunk", "finish", "abort"]}])
        return mgr

    def publish(self, version, drill):
        t = load_tool()
        src = self.dir / "good.bin"
        src.write_bytes(good_image())
        out = self.dir / "d.bin"
        t.write_drill_image("corrupt", src, out)
        device.ota_publish(str(out), version, str(self.dir), "metalio", drill=drill)

    def test_drill_version_is_pushed_once_per_node_even_though_it_does_not_parse(self):
        self.publish("drill-bad-1", True)
        fake = self.Fake()
        mgr = self.manager(fake)
        # ota_publish 把公告寫在 <state-dir>/firmware；這個測試的 Hub 也用同一個目錄
        mgr.dir = self.dir / "firmware"
        run(mgr.maybe_update(5, "n"))
        self.assertIn("finish", fake.calls)                                      # 推了
        fake.calls.clear()
        run(mgr.maybe_update(5, "n"))                                            # 節點開機失敗、退回舊版、重連：同一個演練版不再推
        self.assertEqual(fake.calls, ["status"])
        st = json.loads((self.dir / "firmware" / "ota-status-n.json").read_text())
        self.assertEqual(st["state"], "drill_done", st)

    def test_a_new_drill_version_is_pushed_again(self):
        self.publish("drill-bad-1", True)
        fake = self.Fake()
        mgr = self.manager(fake)
        mgr.dir = self.dir / "firmware"
        run(mgr.maybe_update(5, "n"))
        self.publish("drill-bad-2", True)
        fake.calls.clear()
        run(mgr.maybe_update(5, "n"))
        self.assertIn("finish", fake.calls)

    def test_normal_release_rules_are_unchanged(self):
        t = load_tool()
        good = self.dir / "good.bin"
        good.write_bytes(good_image())
        device.ota_publish(str(good), "v0.2.4", str(self.dir), "metalio")
        fake = self.Fake("v0.2.4")
        mgr = self.manager(fake)
        mgr.dir = self.dir / "firmware"
        run(mgr.maybe_update(5, "n"))
        self.assertEqual(fake.calls, ["status"])                                 # 同版不推
        fake.version = "git-abc1234"
        fake.calls.clear()
        run(mgr.maybe_update(5, "n"))
        self.assertEqual(fake.calls, ["status"])                                 # 開發版（無法解析）照舊不推


class RescueRpc(unittest.TestCase):
    """sys.firmware.rescue：先回覆，才切 factory，才重開機（C 節點的主機版；真機的切換是 Molt 的 boot_factory）。"""

    def node(self, name, *extra):
        return FwNode(name, self.hub.port, wait_ms=60000, extra=("--fw-version", "v0.2.4", *extra))

    async def events(self, node, n, timeout=20.0):
        out = []
        for _ in range(n):
            line = await asyncio.wait_for(node.proc.stdout.readline(), timeout)
            if not line:
                break
            ev = json.loads(line)
            if ev.get("event") in ("boot_factory", "boot_factory_failed", "restart"):
                out.append(ev["event"])
            else:
                n += 1                                                           # 其他事件（cycle 之類）不算
        return out

    def test_rescue_rpc_replies_before_reboot(self):
        async def go():
            from hub import ids
            from hub.firmware import _Caller
            self.hub = Hub(TOKEN)
            await self.hub.start()
            caller = _Caller(self.hub)
            self.hub.register_app(caller)
            node = self.node("resc1", "--rescue-delay-ms", "1500")
            await node.start()
            try:
                await node.wait_in_pool(self.hub)
                t0 = time.monotonic()
                r = await caller.call(ids.node_id_for("resc1"), "fw", "rescue", {})
                took = time.monotonic() - t0
                self.assertTrue(r.get("ok"), r)
                self.assertLess(took, 1.2, "回覆不該等到切 factory 之後（hook 會停 1.5 秒）：%.2f 秒" % took)
                self.assertEqual(await self.events(node, 2), ["boot_factory", "restart"])
            finally:
                self.hub.unregister_app(caller)
                await node.close()
                await self.hub.stop()
        run(go())

    def test_a_failed_switch_does_not_reboot(self):
        async def go():
            from hub import ids
            from hub.firmware import _Caller
            self.hub = Hub(TOKEN)
            await self.hub.start()
            caller = _Caller(self.hub)
            self.hub.register_app(caller)
            node = self.node("resc2", "--factory", "fail")
            await node.start()
            try:
                await node.wait_in_pool(self.hub)
                r = await caller.call(ids.node_id_for("resc2"), "fw", "rescue", {})
                self.assertTrue(r.get("ok"), r)
                self.assertEqual((await self.events(node, 1))[:1], ["boot_factory_failed"])
                rest = []                                                        # 沒切成就不重開機（重開只會回到同一個映像）：讀到這一輪結束（主機版行程結束）都沒有 restart
                while True:
                    line = await asyncio.wait_for(node.proc.stdout.readline(), 5.0)
                    if not line:
                        break
                    rest.append(json.loads(line).get("event"))
                self.assertNotIn("restart", rest)
            finally:
                self.hub.unregister_app(caller)
                await node.close()
                await self.hub.stop()
        run(go())

    def test_a_node_without_a_factory_image_refuses(self):
        async def go():
            from hub import ids
            from hub.firmware import _Caller
            self.hub = Hub(TOKEN)
            await self.hub.start()
            caller = _Caller(self.hub)
            self.hub.register_app(caller)
            node = self.node("resc3", "--factory", "none")
            await node.start()
            try:
                await node.wait_in_pool(self.hub)
                r = await caller.call(ids.node_id_for("resc3"), "fw", "rescue", {})
                self.assertFalse(r.get("ok"), r)
                self.assertTrue(str(r.get("error")).startswith("not_supported"), r)
            finally:
                self.hub.unregister_app(caller)
                await node.close()
                await self.hub.stop()
        run(go())

    def test_cli_rescue_calls_the_method_through_the_hub(self):
        async def go():
            from cli import hubfile
            import os
            self.hub = Hub(TOKEN)
            await self.hub.start()
            td = tempfile.mkdtemp(dir="/var/tmp", prefix="edgeweave-hub-")
            hf = str(Path(td) / "hub.json")
            hubfile.write({"host": "127.0.0.1", "port": self.hub.port, "token": TOKEN, "pid": os.getpid()}, hf)
            node = self.node("resc4")
            await node.start()
            try:
                await node.wait_in_pool(self.hub)
                r = await device.request_rescue(hf, "resc4")
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["node"], "resc4")
                self.assertEqual(await self.events(node, 2), ["boot_factory", "restart"])
            finally:
                await node.close()
                await self.hub.stop()
                shutil.rmtree(td, ignore_errors=True)
        run(go())


def region(text, start, end):
    """text 裡 start 到 end 之間的片段（含 start，不含 end；沒有 end 就到結尾）。"""
    i = text.index(start)
    j = text.index(end, i + len(start)) if end else len(text)
    return text[i:j]


class RescueBuild(Tmp):
    def test_rescue_build_is_lean(self):
        cmake = (MAIN / "CMakeLists.txt").read_text()
        self.assertIn("CONFIG_EW_RESCUE_IMAGE", cmake)
        # 救援映像的分支不列系統層、字型、runtime：之後加進主映像的元件一律放在 NOT 分支
        rescue = region(cmake, "if(CONFIG_EW_RESCUE_IMAGE)", "else()")
        for heavy in ("ew_runtime", "ew_font", "ew_system", "m0_bench", "fonts", "rt_selftest"):
            self.assertNotIn(heavy, rescue)
        self.assertIn("rt_selftest.c", cmake[cmake.index("else()"):])             # 自我測試在主映像那一支
        self.assertRegex((MAIN / "rt_selftest.h").read_text(), r"#if CONFIG_EW_RT_SELFTEST && !CONFIG_EW_RESCUE_IMAGE")
        self.assertIn("rescue_main.c", rescue)
        kc = (MAIN / "Kconfig.projbuild").read_text()
        for sym in ("EW_RESCUE_IMAGE", "EW_DRILL_PANIC_AT_BOOT"):
            m = re.search(r"config %s\n\s+bool .*?\n(.*?)(?=\n    config |\nendmenu)" % sym, kc, re.S)
            self.assertIsNotNone(m, sym)
            self.assertIn("default n", m.group(1), sym)                          # 預設關：正式映像不會帶到
        # 大小上限：救援映像要放得進 factory（0x300000）；建置時檢查
        self.assertEqual(device.RESCUE_MAX_BYTES, 0x300000)
        part = (ROOT / "firmware/idf/metalio/partitions.csv").read_text()
        self.assertRegex(part, r"factory,\s+app,\s+factory,\s+0x20000,\s+0x300000")

    def test_the_rescue_source_does_not_touch_ota(self):
        # 板子層（含 main）不碰 OTA：救援畫面只畫畫面，切 factory 走 node_core → 兼容層 → Molt
        for p in (MAIN / "rescue_main.c", MAIN / "rescue_main.h"):
            t = p.read_text()
            self.assertNotRegex(t, r"boot_factory|esp_ota_|esp_partition|ota::")

    def test_the_rescue_screen_text_is_in_the_source_as_a_prepared_bitmap(self):
        # 「救援模式」四個字預先點陣化進映像（不帶整份字型）；工具與原文都留在 repo 裡
        t = (MAIN / "rescue_main.c").read_text()
        self.assertIn("RESCUE", t)
        self.assertIn("救援模式", t)
        self.assertTrue((ROOT / "tools" / "rescue_glyphs.py").is_file())

    def test_rescue_screen_renders_and_never_overflows(self):
        """救援畫面是純 C：和場景渲染器一起編成主機程式，畫出來、長字串被截短、沒有越界。"""
        tmp = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="rescue-test-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        harness = tmp / "harness.c"
        harness.write_text(r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "rescue_main.h"

static uint8_t fb[480 * 800 + 64];   /* 後面多 64 byte 放哨兵 */

static unsigned black_in(int x0, int y0, int x1, int y1) {
    unsigned n = 0; int x, y;
    for (y = y0; y < y1; y++) for (x = x0; x < x1; x++) n += fb[y * 480 + x] == 1;
    return n;
}

int main(void) {
    static const char *const pal[] = {"white", "black"};
    static const char *const tiers[] = {"small", "medium", "large"};
    weave_spec spec = {480, 800, pal, 2, tiers, 3, 128, 48000, 0};
    char big[400];
    int rc, i;
    const char *ids[] = {"screen", "touch", "home", "prev", "next", "vol_up", "vol_down", "side", "battery", "sleep", "fw", "log", "other"};
    memset(fb + 480 * 800, 0xA5, 64);
    rc = rescue_render(&spec, fb, 480 * 800, "v0.0.0-rescue", "metalio-1", "192.0.2.7");
    printf("render=%d title=%u rule=%u version=%u ip=%u below=%u\n", rc, black_in(48, 110, 432, 206), black_in(48, 316, 432, 320), black_in(24, 356, 456, 380),
           black_in(24, 436, 456, 460), black_in(0, 600, 480, 800));
    memset(big, 'W', sizeof(big) - 1); big[sizeof(big) - 1] = 0;
    memset(fb, 0, 480 * 800);
    rc = rescue_render(&spec, fb, 480 * 800, big, big, big);
    printf("long=%d rightmost_ok=%d\n", rc, black_in(472, 340, 480, 480) == 0);
    rc = rescue_render(&spec, fb, 480 * 800, NULL, NULL, NULL);
    printf("nulls=%d\n", rc);
    printf("sentinel=%d\n", fb[480 * 800] == 0xA5 && fb[480 * 800 + 63] == 0xA5);
    printf("wanted=");
    for (i = 0; i < 13; i++) if (rescue_cap_wanted(ids[i])) printf("%s,", ids[i]);
    printf("\n");
    return 0;
}
''')
        exe = tmp / "harness"
        gen = ROOT / "build" / "gen"
        if not (gen / "weave_contract.h").exists():
            subprocess.run(["make", "-s", "gen"], cwd=ROOT, check=True)
        r = subprocess.run(["gcc", "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-pedantic", "-I" + str(MAIN),
                            "-I" + str(ROOT / "scene"), "-I" + str(gen), str(MAIN / "rescue_main.c"), str(harness),
                            str(ROOT / "scene" / "weave_scene.c"), str(ROOT / "scene" / "font_data.c"), "-o", str(exe)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = subprocess.run([str(exe)], capture_output=True, text=True, check=True)
        lines = out.stdout.splitlines()
        head = dict(kv.split("=") for kv in lines[0].split())
        self.assertEqual(head["render"], "0")
        for k in ("title", "rule", "version", "ip"):
            self.assertGreater(int(head[k]), 0, k)                               # 每一塊都有墨
        self.assertEqual(head["below"], "0")                                     # 下面留白
        self.assertIn("long=0 rightmost_ok=1", lines[1])                         # 長字串截短，右緣不出界
        self.assertEqual(lines[2], "nulls=0")
        self.assertEqual(lines[3], "sentinel=1")
        self.assertEqual(lines[4], "wanted=screen,sleep,fw,log,")                # 救援映像只宣告這四個

    def test_the_glyph_header_matches_the_tool_when_the_font_is_installed(self):
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "rescue_glyphs.py"), "--check"], capture_output=True, text=True)
        if r.returncode == 3:
            self.skipTest("沒有 Noto Sans CJK TC Bold")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_build_knows_the_rescue_variant(self):
        info = device.BOARDS["metalio"]
        self.assertTrue(info.get("rescue"))
        for k, v in device.BOARDS.items():
            if k != "metalio":
                self.assertFalse(v.get("rescue"), k)
        self.assertNotEqual(device.build_dir("metalio", rescue=True), device.build_dir("metalio"))
        with self.assertRaises(device.DeviceError):
            device.build("epd154g", True, rescue=True)                           # 別的板子沒有救援映像

    def test_check_rescue_size_limit(self):
        device.check_rescue_size(0x2FFFFF)
        device.check_rescue_size(0x300000)
        with self.assertRaises(device.DeviceError):
            device.check_rescue_size(0x300001)


if __name__ == "__main__":
    unittest.main()
