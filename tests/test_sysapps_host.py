"""裝置端系統 app（firmware/sysapps）：首頁與關於本機。
- 在裝置模擬（edgeweave-sys-host-shots，和韌體同一組 app）上跑，輸出和 docs/design/metalio-ui/v0.2.5/ 存的參考圖逐像素相同
  （參考圖由同一個工具產生、人工檢視過才存；改了畫面就 EW_UPDATE_REFS=1 重產、再看一次）。
- 同一份 app 也在 Linux 的 weave-rt＋Hub 的 AppHost 上跑得起來（假的能力）：證明沒有只有裝置才能用的 API。
- tools/embed_sysapps.py（嵌入格式在 runtime/embed_apps.py）的產生是決定性的、拒絕壞的 app。"""
import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

import contract
from cli import imaging
from hub.apphost import AppHost
from sim.raster import RasterText
from tests.support import ROOT, build
from tests.support_async import HubEnv, asynctest
from tests.support_sys import SysHost, check_ref

REFS = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.6"
PALETTE = ["white", "black"]
SYSAPPS = ROOT / "firmware" / "sysapps"


def shot(h, name):
    with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
        fb = h.fb(str(Path(d) / "x.fb"))
    return imaging.to_image(480, 800, PALETTE, fb)


def same_as_ref(case, im, name):
    check_ref(case, im, name, REFS)


class Screens(unittest.TestCase):
    """首頁、全部 App、待機頁、通知、編輯首頁的畫面回歸在 tests/test_sys_home.py（docs/design/metalio-ui/v0.2.6/）；這裡留關於本機。"""

    def test_about_matches_reference(self):
        with SysHost(shots=True) as h:
            h.cmd("start")
            h.cmd("launch about")
            self.assertEqual(h.info()["fg_id"], "about")
            same_as_ref(self, shot(h, "about"), "about")

    def test_about_rows_do_not_touch_the_dividers(self):
        """28 px 的值和下面那條線之間要留空（舊版 70 點的列高會壓到線）：每條線上方 8 點內不能有黑點（線本身除外）。"""
        with SysHost(shots=True) as h:
            h.cmd("start")
            h.cmd("launch about")
            im = shot(h, "about").convert("L")
            W, H = im.size
            px = im.load()
            lines = [y for y in range(60, H) if sum(1 for x in range(20, 460) if px[x, y] < 128) > 400]
            lines = [y for i, y in enumerate(lines) if i == 0 or y - lines[i - 1] > 3]
            self.assertGreaterEqual(len(lines), 8)
            for y in lines[1:]:
                gap = [sum(1 for x in range(20, 460) if px[x, yy] < 128) for yy in range(y - 8, y)]
                self.assertEqual(sum(gap), 0, "第 %d 列的字壓到分隔線" % y)

    def test_home_lists_only_the_system_apps_in_the_app_list(self):
        with SysHost(shots=True) as h:
            h.cmd("start")
            h.key("right")
            self.assertEqual(h.info()["fg_id"], "home")            # App 是首頁的第三片，不是另一個 app
            h.touch(89, 172)                                       # 第一個：關於本機（通知併進首頁的第一片；沒有任何測試 app）
            self.assertEqual(h.info()["fg_id"], "about")
            h.key("left")
            h.key("right")
            h.touch(239, 172)                                      # 第二個：設定
            self.assertEqual(h.info()["fg_id"], "settings")
            h.key("left")
            h.key("right")
            h.touch(389, 172)                                      # 第三格沒有東西：點了不會開任何 app
            self.assertEqual(h.info()["fg_id"], "home")
            h.touch(89, 304)                                       # 第二列沒有東西
            self.assertEqual(h.info()["fg_id"], "home")

    def test_about_works_offline_and_says_so(self):
        """Hub 沒連上時關於本機照常顯示（連線那一欄寫離線）；連上之後下一次重畫換成已連上。"""
        with SysHost(shots=True) as h:
            h.cmd("start")
            h.cmd("launch about")
            offline = h.info()["fb_sha"]
            h.cmd("hub up")
            h.step(31000)                                          # 每 30 秒重畫一次
            self.assertNotEqual(h.info()["fb_sha"], offline)
            self.assertEqual(h.info()["failures"], 0)

    def test_status_bar_shows_no_ids_or_utc(self):
        for p in sorted(SYSAPPS.rglob("*.lua")) + sorted(SYSAPPS.rglob("*.toml")):
            text = p.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"UTC|node_id|boot_id", p.name)


class SameAppOnTheHub(unittest.TestCase):
    """firmware/sysapps 的 app 在 Hub 的 AppHost（weave-rt）上用假的能力跑：沒有只有裝置才能用的 API。"""

    def app_dir(self, name):
        d = Path(tempfile.mkdtemp(prefix="sysapp-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, d, True)
        app = d / name
        shutil.copytree(SYSAPPS / name, app)
        return app

    async def fake_device(self, env, calls):
        rt = RasterText()
        screen = {"id": "screen", "kind": "display.scene", "data": {}, "methods": ["show", "snapshot"],
                  "spec": {"width": 480, "height": 800, "palette": PALETTE, "font_tiers": ["small", "medium", "large"],
                           "max_elements": 128, "max_mask_bytes": 48000, "refresh": "slow", "sleepy": False}}
        decls = [screen,
                 {"id": "text", "kind": "raster.text", "data": {}, "methods": ["render"], "spec": {}},
                 {"id": "apps", "kind": "sys.apps", "data": {}, "methods": ["list", "launch", "stop"], "spec": {}},
                 {"id": "status", "kind": "sys.status", "data": {}, "methods": ["get"], "spec": {}},
                 {"id": "net", "kind": "net.status", "data": {"changed": 0x121, "synced": 0x127}, "methods": ["get"], "spec": {}},
                 {"id": "chrome", "kind": "ui.chrome", "data": {"back": 0x122, "bell": 0x123}, "methods": ["set", "get"], "spec": {}},
                 {"id": "clock", "kind": "sys.clock", "data": {"minute": 0x126}, "methods": ["now"], "spec": {}},
                 {"id": "widget", "kind": "ui.widget", "data": {}, "methods": ["publish", "clear", "list", "get", "place", "reset"], "spec": {}},
                 {"id": "notify", "kind": "sys.notify", "data": {}, "methods": ["list", "count", "mark_read", "post"], "spec": {}},
                 {"id": "fw", "kind": "sys.firmware", "data": {"progress": 0x120}, "methods": ["status"], "spec": {}}]
        client = await env.client("fakedev", decls)

        def handler(src, req):
            calls.append((req["cap"], req["method"]))
            a = req["args"]
            if req["cap"] == "text":
                r = rt.render(a["text"], a["px"], a["max_width"])
                return {"w": r["w"], "h": r["h"], "bits": r["bits"]}
            if req["cap"] == "screen":
                calls.append(("scene", a["scene"]))
                return {"ok": True}
            if req["cap"] == "apps":
                return {"apps": [{"id": "about", "name": "關於本機", "mark": "機", "tag": "", "current": False}]}
            if req["cap"] == "status":
                return {"name": "測試機", "version": "v9", "battery": 80, "boots": 3,
                        "reset": "software", "uptime_s": 3700, "heap_free_kb": 200}
            if req["cap"] == "net":
                return {"link": "wifi", "online": True, "hub": True, "last_sync": 0}
            if req["cap"] == "chrome":
                return {"mode": "full", "title": "", "back": False, "rect": {"x": 0, "y": 98, "w": 480, "h": 702}}
            if req["cap"] == "clock":
                return {"epoch": 1795500300, "tz_offset_min": 480, "y": 2026, "mo": 11, "d": 24, "h": 14, "mi": 5, "s": 0, "wday": 2, "source": "rtc"}
            if req["cap"] == "widget":
                if req["method"] == "list":
                    return {"widgets": [], "has_layout": False}
                return {"ok": True}
            if req["cap"] == "notify":
                return {"unread": 0, "items": []}
            if req["cap"] == "fw":
                return {"version": "v9", "slot": "ota_0", "pending": False, "image": "x", "rejected": False}
            return {"ok": False, "error": "unexpected"}

        client.rpc_handler = handler
        return client

    async def wait_scene(self, calls, timeout=8.0):
        end = asyncio.get_running_loop().time() + timeout
        while not any(c[0] == "scene" for c in calls):
            if asyncio.get_running_loop().time() > end:
                raise AssertionError("app 沒有畫出畫面：%s" % calls)
            await asyncio.sleep(0.05)
        return [c for c in calls if c[0] == "scene"][-1][1]

    @asynctest
    async def test_about_runs_on_the_hub(self, env):
        build("build/weave-rt")
        calls = []
        await self.fake_device(env, calls)
        host = AppHost(env.hub, self.app_dir("about"))
        await host.start()
        try:
            scene = await self.wait_scene(calls)
        finally:
            await host.stop()
        self.assertGreater(len(scene["elements"]), 10)
        self.assertEqual(env.trace.find("app_error"), [])
        self.assertIn(("status", "get"), calls)

    @asynctest
    async def test_home_runs_on_the_hub(self, env):
        build("build/weave-rt")
        calls = []
        await self.fake_device(env, calls)
        host = AppHost(env.hub, self.app_dir("home"))
        await host.start()
        try:
            await self.wait_scene(calls)
        finally:
            await host.stop()
        self.assertIn(("widget", "list"), calls)
        self.assertEqual(env.trace.find("app_error"), [])

    def test_no_explanations_or_caveats_are_drawn_on_the_device(self):
        """擁有者的規則（2026-11-24）：畫面只有標題、資料、動作名稱和（空狀態的）一行；說明與但書搬到 docs/design/metalio-ui.md。"""
        removed = ("時間每 10 分鐘更新一次", "App 發布小工具之後", "長按一個 App 看它的設定", "提醒、主機的消息", "還不能在這裡選",
                   "點「完成」離開", "長按首頁空白處進來", "中鍵、右鍵翻頁", "只有 2、3、5、6", "電子紙畫面用久了", "建議值", "現在就清",
                   "把待機畫面下方的滑桿", "閒置這麼久", "每一項只有幾個大選項", "更新由主機推送", "依序試", "新網路的密碼", "借網路走藍牙",
                   "內建 = 系統帶的", "在主機或手機上改", "（含這一次）", "App 宣告的", "系統管，App 改不了", "通知的來源還沒接上", "（預留）")
        for p in sorted(SYSAPPS.rglob("*.lua")):
            text = "\n".join(l.split("--")[0] for l in p.read_text(encoding="utf-8").splitlines())    # 註解不算畫面
            for phrase in removed:
                self.assertNotIn(phrase, text, "%s 又把說明畫回畫面：%s" % (p.name, phrase))
        c = (ROOT / "firmware" / "ew_system" / "metalio" / "shutdown_screen.c").read_text(encoding="utf-8")
        for phrase in ("即將關機，請充電", "請先充電"):
            self.assertNotIn(phrase, c)

    def test_sysapps_only_require_weave_and_their_own_modules(self):
        for p in sorted(SYSAPPS.rglob("*.lua")):
            for name in re.findall(r"require\s*\(?\s*[\"']([\w.]+)[\"']", p.read_text(encoding="utf-8")):
                self.assertIn(name, ("weave",), "%s 用了 %s" % (p, name))


class EmbedApps(unittest.TestCase):
    def gen(self, *dirs):
        out = Path(tempfile.mkdtemp(prefix="embed-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, out, True)
        target = out / "t.c"
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "embed_sysapps.py"), str(target)] + [str(d) for d in dirs],
                           capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        return r, target

    def test_output_is_deterministic_and_has_the_system_apps(self):
        a, ta = self.gen(SYSAPPS)
        b, tb = self.gen(SYSAPPS)
        self.assertEqual((a.returncode, b.returncode), (0, 0), a.stderr)
        self.assertEqual(ta.read_bytes(), tb.read_bytes())
        text = ta.read_text()
        self.assertIn("ew_builtin_apps_count = 6;", text)           # each app is its manifest (app.cbor) and its .lua files
        self.assertIn("m_home[]", text)
        self.assertIn("m_about[]", text)
        self.assertIn("ew_bytes_fields", text)

    def test_app_id_must_match_its_directory_and_needs_must_be_in_the_contract(self):
        d = Path(tempfile.mkdtemp(prefix="embed-src-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, d, True)
        (d / "x").mkdir()
        (d / "x" / "app.toml").write_text('id = "y"\n', encoding="utf-8")
        (d / "x" / "main.lua").write_text("", encoding="utf-8")
        r, _ = self.gen(d)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("目錄名稱", r.stderr)
        (d / "x" / "app.toml").write_text('id = "x"\n[needs.a]\nkind = "teleport"\n', encoding="utf-8")
        r, _ = self.gen(d)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("不在契約", r.stderr)

    def test_bytes_fields_come_from_the_contract(self):
        sys.path.insert(0, str(ROOT / "runtime"))
        try:
            import embed_apps
        finally:
            sys.path.pop(0)
        names = embed_apps.bytes_field_names(contract.load())
        self.assertIn("bits", names)
        self.assertNotIn("text", names)


if __name__ == "__main__":
    unittest.main()
