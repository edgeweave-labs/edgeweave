"""首頁三片面板（通知｜首頁｜App）、待機頁與編輯首頁（Metalio 第二波 T8，首頁改版 2026-11-24）：在 build/fw/edgeweave-sys-host（和韌體同一份系統層與 app）上跑腳本情境。
畫面回歸的參考圖在 docs/design/metalio-ui/v0.2.12/（三片面板與軟鍵標籤；待機頁在 v0.2.10/；EW_UPDATE_REFS=1 重產、人工檢視過才存）。
測試用的 app（tests/sysapps/t_w*）只進測試版模擬，韌體要 Kconfig EW_SYS_TESTAPPS 才帶。"""
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from cli import imaging
from contract import cbor
from sim.raster import RasterText
from tests.support import ROOT
from tests.support_sys import SysHost, check_ref

REFS = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.6"
REFS_V029 = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.9"        # 首頁（日期行右端的「設定」按鈕）改版後的參考圖；待機頁（滑動解鎖滑桿）在 v0.2.10/
V029 = {"home-default", "home", "home-offline"}
REFS_V0210 = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.10"      # 待機頁改成「滑動解鎖」滑桿
V0210 = {"standby", "homeedit"}                                   # 待機頁的滑桿；編輯首頁沒有改
REFS_V0212 = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.12"      # 首頁改成三片面板（通知｜首頁｜App）
V0212 = {"home", "home-default", "home-offline", "applist", "notify", "notify-empty", "softkeys"}
REFS_V0219 = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.19"      # PWR-3: the lock screen shows the time of the last sync and has no local status card; the paused clock
V0219 = {"standby", "standby-paused"}
MID = 668 + 32                       # 滑桿軌道（metalio_shell.h：x 32–448、y 668–732）正中的 y
KNOB = 64                            # 滑塊中心的 x
PALETTE = ["white", "black"]
RASTER = RasterText()
CELL_A = (20, 158, 214, 120)        # 首頁第一格（小格）
CELL_B = (246, 158, 214, 120)       # 第二個小格
BELL = (354, 18)                    # 狀態列的鈴鐺
TITLE = {"notify": (36, 60), "home": (100, 60), "apps": (165, 60)}   # 樞紐標題列的三個標題（點一下跳過去）


def panel(h):
    """首頁 app 最後一次交給螢幕的那一頁：(片, 第幾頁, 共幾頁, 是不是用畫好的)；從 app 的 log 讀。"""
    for line in reversed(h.logs):
        m = re.search(r"pivot \w+ panel=(\w+) page=(\d+)/(\d+) cached=(\d)", line)
        if m:
            return m.group(1), int(m.group(2)), int(m.group(3)), m.group(4) == "1"
    return None


def swipe(h, x0, y0, x1, y1, steps=4):
    """一下滑動：down、幾個 move、up（座標線性內插）。"""
    h.touch(x0, y0, "down")
    for i in range(1, steps + 1):
        h.touch(x0 + (x1 - x0) * i // steps, y0 + (y1 - y0) * i // steps, "move")
    h.touch(x1, y1, "up")


def image(h):
    with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
        fb = h.fb(str(Path(d) / "x.fb"))
    return imaging.to_image(480, 800, PALETTE, fb)


def crop(im, box):
    x, y, w, hh = box
    return im.crop((x, y, x + w, y + hh)).convert("L").tobytes()


def black(im, box):
    return sum(1 for v in crop(im, box) if v < 128)


def same_as_ref(case, im, name):
    refs = REFS_V0212 if name in V0212 else REFS_V0210 if name in V0210 else REFS_V029 if name in V029 else REFS
    check_ref(case, im, name, refs, REFS_V0219 if name in V0219 else None)


def mask(text, px, x=10, y=10):
    r = RASTER.render(text, px, 200)
    return {"kind": "mask", "x": x, "y": y, "w": r["w"], "h": r["h"], "color": "black", "bits": r["bits"]}


def remote_args(app, name, size, elements, h=None):
    a = {"size": size, "scene": {"background": "white", "elements": elements}, "app": app, "name": name}
    if h:
        a["h"] = h
    return cbor.dumps(a).hex()


def ext(h, method, args_hex):
    ev = [e for e in h.cmd("ext %s %s" % (method, args_hex)) if e["event"] == "ext"][0]
    res = cbor.loads(bytes.fromhex(ev["result"])) if ev["rc"] == 0 and ev["result"] else None
    return ev["rc"], res


def tile_xy(i, cols=3, left=20, top=112, w=138, h=120, gap=12):
    return left + (i % cols) * (w + gap) + w // 2, top + (i // cols) * (h + gap) + h // 2


def long_press(h, x, y, ms=700):
    h.touch(x, y, "down")
    h.step(ms)
    h.touch(x, y, "up")


def fresh_kv():
    d = Path(tempfile.mkdtemp(prefix="ew-kv-", dir="/var/tmp"))
    return d


class HomeBehavior(unittest.TestCase):
    def setUp(self):
        self.kv = fresh_kv()
        self.addCleanup(shutil.rmtree, self.kv, True)

    def host(self, *opts, shots=False):
        return SysHost("--kv", str(self.kv), *opts, shots=shots)

    def test_boot_pass_publishes_local_widget_without_drawing_it(self):
        """首頁之前系統讓「本機」安靜地跑一下（只發布快照）：開機只畫一次畫面（首頁），首頁上已經有「本機」那一格。"""
        with self.host(shots=True) as h:
            h.cmd("start")
            inf = h.info()
            self.assertEqual((inf["fg_id"], inf["presents"], inf["passes"], inf["failures"]), ("home", 1, 1, 0))
            self.assertGreater(black(image(h), CELL_A), 200)

    def test_home_shows_latest_snapshot_per_app(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_wpub")                          # 發布一張 small
            self.assertTrue(h.log_has("publish small ok=true"), h.logs)
            h.key("left")
            home = image(h)
            self.assertGreater(black(home, CELL_B), 200)    # 第二個小格：t_wpub 的快照（本機在第一格）
            before = crop(home, CELL_B)
            h.cmd("launch t_wpub")
            h.key("right")                                  # 換成 wide（取代同一個 app 的上一張）
            self.assertTrue(h.log_has("publish wide ok=true"), h.logs)
            h.key("left")
            home2 = image(h)
            self.assertNotEqual(crop(home2, CELL_B), before)
            self.assertGreater(black(home2, (20, 290, 440, 90)), 200)   # wide 整排在第二列

    def test_snapshot_survives_reboot(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_wpub")
        with self.host() as h2:                             # 同一個 kv 目錄再開一次＝重開機：沒有開 t_wpub，首頁仍有它的快照
            h2.cmd("start")
            self.assertGreater(black(image(h2), CELL_B), 200)
            self.assertFalse(h2.log_has("publish small"))

    def test_widget_scene_outside_the_cell_is_rejected(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_wbad")
            self.assertTrue(h.log_has("bad publish ok=false out_of_cell: 第 2 個元素"), h.logs)
            self.assertTrue(h.log_has("bad polyline ok=false out_of_cell"), h.logs)
            h.key("left")
            self.assertEqual(black(image(h), CELL_B), 0)    # 被拒絕的不會出現在首頁

    def test_oversized_snapshot_rejected(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_wbig")
            self.assertTrue(h.log_has("big publish ok=false too_large"), h.logs)

    def test_widget_rules_for_undeclared_and_non_system_apps(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_wundeclared")
            self.assertTrue(h.log_has("undeclared publish ok=false not_declared"), h.logs)
            h.cmd("launch t_wnonsys")
            self.assertTrue(h.log_has("nonsys list ok=false place ok=false post ok=false count ok=true"), h.logs)
            self.assertEqual(h.info()["failures"], 0)

    def test_remote_snapshot_marked_when_hub_is_down(self):
        els = [mask("家裡現況", 28)]
        with self.host() as h:
            h.cmd("start")
            rc, res = ext(h, "publish", remote_args("home-status", "家裡現況", "wide", els, 100))
            self.assertEqual((rc, res), (0, {"ok": True}))
            h.cmd("hub up")
            h.step(61000)                                    # 首頁每分鐘重讀一次
            up = image(h)
            h.cmd("hub down")
            h.step(61000)
            down = image(h)
            box = (20, 290, 440, 100)
            self.assertNotEqual(crop(up, box), crop(down, box))
            row = lambda im: [v < 128 for v in im.convert("L").crop((20, 290, 460, 291)).tobytes()]
            self.assertTrue(all(row(up)[20:420]))            # 主機連著：實線外框
            self.assertFalse(all(row(down)[20:420]))         # 離線：虛線外框
            self.assertGreater(black(down, box), 100)        # 最後一張快照仍然顯示

    def test_remote_publish_rules(self):
        with self.host() as h:
            h.cmd("start")
            ok = remote_args("r1", "遠端一", "small", [mask("一", 28)])
            self.assertEqual(ext(h, "publish", ok), (0, {"ok": True}))
            rc, res = ext(h, "publish", remote_args("about", "冒名", "small", [mask("一", 28)]))
            self.assertFalse(res["ok"])                      # 不能蓋掉本機 app 的快照
            rc, res = ext(h, "publish", remote_args("r2", "超出", "small", [{"kind": "rect", "x": 200, "y": 0, "w": 30, "h": 5, "color": "black", "filled": True}]))
            self.assertIn("out_of_cell", res["error"])
            rc, res = ext(h, "publish", cbor.dumps({"size": "small", "scene": {"background": "white", "elements": []}}).hex())
            self.assertIn("app", res["error"])               # 沒帶 app 名稱
            self.assertNotEqual(ext(h, "list", cbor.dumps({}).hex())[0], 0)   # list／get 不經網路
            self.assertEqual(ext(h, "clear", cbor.dumps({"app": "r1"}).hex()), (0, {"ok": True}))

    def test_declared_widget_is_a_node_capability_too(self):
        """板子宣告了 ui.widget：經 node_core 的 dispatch 也走同一條路（網路上的 Hub app 用這條）。"""
        with self.host() as h:
            h.cmd("start")
            ev = [e for e in h.cmd("nodecall widget publish " + remote_args("r1", "遠端一", "small", [mask("一", 28)])) if e["event"] == "nodecall"][0]
            self.assertEqual(ev["rc"], 0)
            self.assertEqual(cbor.loads(bytes.fromhex(ev["result"]))["ok"], True)
            ev = [e for e in h.cmd("nodecall widget list " + cbor.dumps({}).hex()) if e["event"] == "nodecall"][0]
            self.assertEqual(cbor.loads(bytes.fromhex(ev["result"]))["ok"], False)   # 只給系統 app 的方法：不經網路，回 not_supported

    def test_boot_lands_on_home_and_keys_move_between_the_three_panels_without_wrapping(self):
        with self.host() as h:
            h.cmd("start")
            self.assertEqual(panel(h)[:2], ("home", 1))                 # 開機停在中間的首頁
            h.key("middle")                                              # 首頁第一頁按上一頁＝換到左邊那片（通知）
            self.assertEqual(panel(h)[0], "notify")
            h.key("middle")                                              # 最左邊：不繞圈，什麼都不發生
            self.assertEqual(panel(h)[0], "notify")
            h.key("right")                                               # 通知的最後一頁按下一頁＝換到首頁
            self.assertEqual(panel(h)[:2], ("home", 1))
            h.key("right")
            self.assertEqual(panel(h)[:2], ("apps", 1))
            while panel(h)[1] < panel(h)[2]:                             # 翻到 App 的最後一頁
                h.key("right")
            n = h.info()["presents"]
            h.key("right")                                               # 最右邊：不繞圈、不刷新
            self.assertEqual((panel(h)[0], h.info()["presents"]), ("apps", n))
            h.key("left")                                                # 左鍵永遠回到首頁那一片
            self.assertEqual((h.info()["fg_id"], panel(h)[:2]), ("home", ("home", 1)))
            h.key("vol_up")                                              # 音量＋＝下一頁（預設）
            self.assertEqual(panel(h)[0], "apps")
            h.key("vol_down")
            self.assertEqual(panel(h)[0], "home")

    def test_a_panel_switch_is_one_refresh_and_does_not_relaunch_the_app(self):
        """換片只換畫面：不重開 Lua（launches 不變）、一次刷新（乾淨的畫面局部；畫面有殘影債就是搭便車的快速整頁，tests/test_epd_system_wiring.py）；回到看過的那一片用畫好的（cached）。"""
        with self.host(shots=True) as h:
            h.cmd("start")
            before = h.info()
            for name in ("notify", "apps", "home", "notify"):
                got = h.touch(*TITLE[name])
                pres = [e for e in got if e["event"] == "present"]
                self.assertEqual(len(pres), 1, name)                              # 一次刷新（局部，或有債時搭便車整頁）
                self.assertEqual(pres[0]["partial"], 0 if pres[0]["fast"] else 1, name)
            inf = h.info()
            self.assertEqual((inf["launches"], inf["passes"]), (before["launches"], before["passes"]))
            self.assertEqual(panel(h), ("notify", 1, 1, True))                   # 第二次看到通知：畫好的直接用

    def test_titles_the_bell_and_swipes_all_change_panel(self):
        with self.host() as h:
            h.cmd("start")
            h.touch(*BELL)
            self.assertEqual((h.info()["fg_id"], panel(h)[0]), ("home", "notify"))     # 鈴鐺＝跳到通知那一片，不是另開 app
            h.touch(*TITLE["apps"])
            self.assertEqual(panel(h)[0], "apps")
            swipe(h, 400, 400, 250, 410)                                               # 往左滑＝往右一片：已經是最右邊
            self.assertEqual(panel(h)[0], "apps")
            swipe(h, 100, 400, 300, 380)                                               # 往右滑＝往左一片
            self.assertEqual(panel(h)[0], "home")
            swipe(h, 100, 400, 300, 380)
            self.assertEqual(panel(h)[0], "notify")
            swipe(h, 400, 400, 250, 410)
            self.assertEqual(panel(h)[0], "home")

    def test_short_or_diagonal_drags_do_not_change_panel_and_the_swipe_swallows_the_tap(self):
        with self.host() as h:
            h.cmd("start")
            n = h.info()["presents"]
            swipe(h, 300, 400, 220, 400)                                               # 80 px：不夠
            swipe(h, 400, 400, 250, 480)                                               # 斜的
            self.assertEqual((panel(h)[0], h.info()["presents"]), ("home", n))
            swipe(h, 400, 170, 250, 180)                                               # 起點在小工具上：滑動不會變成點小工具
            self.assertEqual((h.info()["fg_id"], panel(h)[0]), ("home", "apps"))

    def test_apps_panel_pages_with_keys_and_vertical_swipes(self):
        with self.host() as h:                               # 測試版有很多 app：不只一頁
            h.cmd("start")
            h.touch(*TITLE["apps"])
            self.assertEqual(panel(h)[:2], ("apps", 1))
            self.assertGreater(panel(h)[2], 1)
            p1 = crop(image(h), (0, 90, 480, 680))
            h.key("right")
            self.assertEqual(panel(h)[:2], ("apps", 2))
            p2 = crop(image(h), (0, 90, 480, 680))
            self.assertNotEqual(p1, p2)
            h.key("middle")
            self.assertEqual(crop(image(h), (0, 90, 480, 680)), p1)
            swipe(h, 240, 600, 240, 400)                                                # 手指往上＝下一頁
            self.assertEqual(panel(h)[:2], ("apps", 2))
            swipe(h, 240, 400, 240, 600)                                                # 手指往下＝上一頁
            self.assertEqual(panel(h)[:2], ("apps", 1))
            swipe(h, 240, 400, 240, 600)                                                # 第一頁再往下：不換片
            self.assertEqual(panel(h)[:2], ("apps", 1))
            h.key("right")
            h.key("middle", "long")                                                     # 長按沒有系統層的額外功能（不跳第一頁）
            self.assertEqual(panel(h)[:2], ("apps", 2))
            self.assertEqual(h.info()["fg_id"], "home")

    def test_apps_panel_tap_opens_app_and_long_press_opens_the_app_settings_page(self):
        with self.host() as h:
            h.cmd("start")
            h.touch(*TITLE["apps"])
            h.touch(*tile_xy(0))                             # 第一個：關於本機（通知併進首頁的第一片，不在清單裡）
            self.assertEqual(h.info()["fg_id"], "about")
            h.key("left")
            h.touch(*TITLE["apps"])
            long_press(h, *tile_xy(1))
            self.assertEqual(h.info()["fg_id"], "settings")   # 長按一個 App：設定 app 直接停在它的設定頁（T9 的 sys.settings.open）

    def test_the_old_notify_and_applist_pages_are_gone_and_left_long_opens_the_notify_panel(self):
        """通知與全部 App 併進首頁的面板，只剩這一份來源：舊的 app id（notify、applist）不存在了（repo 裡沒有任何呼叫端，沒有留別名）；
        左鍵長按直接開首頁、停在通知那一片，只用一次；左鍵永遠回首頁那一片。"""
        with self.host() as h:
            h.cmd("start")
            for old in ("applist", "notify"):
                h.cmd("launch " + old)
                inf = h.info()
                self.assertEqual(inf["fg_id"], "home", old)
                self.assertIn("找不到 app", inf["notice"], old)
            h.key("left", "long")
            self.assertEqual((h.info()["fg_id"], panel(h)[0]), ("home", "notify"))
            h.key("left")
            self.assertEqual((h.info()["fg_id"], panel(h)[0]), ("home", "home"))
            h.cmd("launch home")
            self.assertEqual(panel(h)[0], "home")                                          # 只用一次

    def test_home_panel_pages_with_keys_when_widgets_overflow(self):
        with self.host() as h:
            h.cmd("start")
            for i in range(5):                               # 5 張 160 高的整排：一頁放不下
                ext(h, "publish", remote_args("r%d" % i, "遠端%d" % i, "wide", [mask("第%d張" % i, 28)], 160))
            h.key("left")
            p1 = image(h)
            n = panel(h)[2]
            self.assertGreater(n, 1)
            h.key("right")
            self.assertEqual(panel(h)[:2], ("home", 2))
            p2 = image(h)
            self.assertNotEqual(crop(p1, (0, 90, 480, 670)), crop(p2, (0, 90, 480, 670)))
            h.key("middle")
            self.assertEqual(crop(image(h), (0, 90, 480, 670)), crop(p1, (0, 90, 480, 670)))
            for _ in range(n - 1):                           # 翻到首頁的最後一頁
                h.key("right")
            self.assertEqual(panel(h)[:2], ("home", n))
            h.key("right")                                   # 最後一頁再按右鍵＝換到 App
            self.assertEqual(panel(h)[0], "apps")
            h.key("middle")                                  # App 第一頁按中鍵＝回到首頁的最後一頁
            self.assertEqual(panel(h)[:2], ("home", n))

    def test_long_press_blank_opens_homeedit(self):
        with self.host() as h:
            h.cmd("start")
            h.touch(240, 500)                                # 點一下空白：什麼都不會發生
            self.assertEqual(h.info()["fg_id"], "home")
            long_press(h, 240, 500, 300)                     # 太短不算
            self.assertEqual(h.info()["fg_id"], "home")
            long_press(h, 100, 190)                          # 長按小工具：不是空白處
            self.assertEqual(h.info()["fg_id"], "home")
            long_press(h, 240, 500)
            self.assertEqual(h.info()["fg_id"], "homeedit")
            h.key("left")
            self.assertEqual(h.info()["fg_id"], "home")

    def test_homeedit_reorder_persists(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_wpub")
            h.key("left")
            home = image(h)
            a, b = crop(home, CELL_A), crop(home, CELL_B)    # 本機、t_wpub
            long_press(h, 240, 500)
            h.touch(380, 134)                                # 第一列（本機）的「↓」
            h.touch(400, 760)                                # 完成：回首頁（再看一次順序）
            self.assertEqual(h.info()["fg_id"], "home")
            home = image(h)
            self.assertEqual((crop(home, CELL_A), crop(home, CELL_B)), (b, a))
        with self.host() as h2:                              # 重開機之後順序還在
            h2.cmd("start")
            home = image(h2)
            self.assertEqual((crop(home, CELL_A), crop(home, CELL_B)), (b, a))

    def test_homeedit_remove_add_and_reset(self):
        with self.host() as h:
            h.cmd("start")
            before = crop(image(h), CELL_A)
            long_press(h, 240, 500)
            h.touch(430, 134)                                 # 拿掉（×）
            h.touch(400, 760)
            self.assertNotEqual(crop(image(h), CELL_A), before)   # 首頁沒有它了（換成「還沒有小工具」那一行）
            long_press(h, 240, 500)
            h.touch(80, 224)                                 # 「還可以加的」裡的「＋ 關於本機」
            h.touch(400, 760)
            self.assertEqual(crop(image(h), CELL_A), before)
            long_press(h, 240, 500)
            h.touch(430, 84)
            h.touch(120, 760)                                # 恢復預設：全部放回首頁
            h.touch(400, 760)
            self.assertEqual(crop(image(h), CELL_A), before)

    def test_standby_redraws_clock_on_timer_only_partially(self):
        with self.host(shots=True) as h:
            h.cmd("start")
            h.cmd("lock_request")
            inf = h.info()
            self.assertEqual((inf["fg_id"], inf["standby"]), ("standby", 1))
            sha, partial, full = inf["fb_sha"], inf["partial"], inf["full"]
            h.step(590000)                                   # 14:14:50：頁面上還是 14:05
            h.cmd("timer_wake")                              # light sleep 的計時器醒來
            inf = h.info()
            self.assertNotEqual(inf["fb_sha"], sha)          # 時鐘換成 14:14
            self.assertEqual((inf["partial"], inf["full"]), (partial + 1, full))   # 只局部刷新時鐘那一塊
            im = image(h)
            self.assertEqual(black(im, (0, 300, 480, 400)) > 0, True)

    def slide(self, h, x0=KNOB, x1=370, y=MID, steps=5, down=True):
        """一下橫拖：down、幾個 move、up（down=False＝觸控同時叫醒晶片，第一個 down 遺失）。預設從滑塊拖到軌道的 85%。"""
        if down:
            h.touch(x0, y, "down")
        for i in range(1, steps + 1):
            h.touch(x0 + (x1 - x0) * i // steps, y, "move")
        h.touch(x1, y, "up")

    def test_connection_change_updates_home_and_the_local_widget_without_waiting_for_the_timer(self):
        """開機後 Wi-Fi 與主機過幾秒才連上：首頁的「本機」小格和狀態列馬上換成「主機已連上、Wi-Fi 已連線」，不用等每分鐘的計時器（也不受 20 秒的快照間隔限制）。"""
        with self.host(shots=True) as h:
            h.cmd("wifi down")
            h.cmd("start")
            offline = image(h)
            self.assertEqual(h.info()["fg_id"], "home")
            h.cmd("wifi up")                                 # 沒有 step：時間沒有往前走
            h.cmd("hub up")
            inf = h.info()
            self.assertEqual((inf["fg_id"], inf["failures"]), ("home", 0))
            online = image(h)
        with self.host(shots=True) as g:                     # 對照：一開機就全部連上的首頁
            g.cmd("hub up")
            g.cmd("start")
            ref = image(g)
        BAR = (0, 0, 480, 38)
        self.assertNotEqual(crop(offline, CELL_A), crop(online, CELL_A))
        self.assertNotEqual(crop(offline, BAR), crop(online, BAR))                       # 狀態列的 Wi-Fi 圖示也換了
        self.assertEqual(crop(online, CELL_A), crop(ref, CELL_A))
        self.assertEqual(crop(online, BAR), crop(ref, BAR))

    def test_connection_change_with_no_flip_costs_nothing(self):
        """旗標沒有翻轉就不重開首頁、不重畫（墨水屏刷新很貴）；翻轉才多一輪。"""
        with self.host() as h:
            h.cmd("hub up")
            h.cmd("start")
            before = h.info()
            h.cmd("hub up")
            h.cmd("wifi up")                                 # 已經是這個狀態
            same = h.info()
            for k in ("launches", "passes", "presents", "partial", "full", "fb_sha"):
                self.assertEqual(same[k], before[k], k)
            h.cmd("hub down")                                # 真的翻轉：重跑一輪快照更新（不到 20 秒也跑）
            flipped = h.info()
            self.assertEqual(flipped["passes"], before["passes"] + 1)

    def test_connection_change_while_the_user_is_on_the_second_home_page_only_redraws(self):
        """首頁翻到第二頁時不重開首頁（不打斷翻頁），只重畫目前這一頁。"""
        with self.host(shots=True) as h:
            h.cmd("start")
            for i in range(8):                                # 小工具多到要兩頁
                ext(h, "publish", remote_args("w%d" % i, "格%d" % i, "wide", [mask("格%d" % i, 16, 14, 10)], 150))
            h.cmd("launch home")
            h.key("right")
            launches = h.info()["launches"]
            h.cmd("hub up")
            self.assertEqual(h.info()["launches"], launches)
            self.assertEqual(h.info()["fg_id"], "home")

    def standby_in(self, h, app="t_hello"):
        h.cmd("start")
        h.cmd("launch " + app)
        h.cmd("lock_request")
        self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("standby", 1))

    def test_standby_tap_does_not_unlock_or_redraw(self):
        """不小心碰到不會解鎖，也不會刷新墨水屏（刷新很貴）。"""
        with self.host() as h:
            self.standby_in(h)
            before = h.info()
            for _ in range(3):
                h.touch(100, 100, "down")
                h.touch(100, 100, "up")
                h.touch(100, 100, "tap")
            after = h.info()
            self.assertEqual((after["fg_id"], after["standby"]), ("standby", 1))
            for k in ("presents", "partial", "full", "fb_sha"):
                self.assertEqual(after[k], before[k], k)

    def test_standby_tap_on_the_knob_does_not_unlock(self):
        with self.host() as h:
            self.standby_in(h)
            h.touch(KNOB, MID, "down")
            h.touch(KNOB, MID, "up")
            h.touch(KNOB, MID, "tap")
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("standby", 1))

    def test_standby_drags_that_are_not_the_slider_do_not_unlock(self):
        with self.host() as h:
            self.standby_in(h)
            before = h.info()
            self.slide(h, x1=32 + 416 * 60 // 100 + 0)                         # 只拖到 60%
            self.slide(h, x0=360, x1=440)                                      # 從 79% 起：超過 70%，而且只往右 80 px
            self.slide(h, x0=440, x1=64)                                       # 右到左
            self.slide(h, y=400, x1=440)                                       # 帶子外
            h.touch(KNOB, MID, "down")
            h.touch(300, MID - 250, "move")
            h.touch(440, MID - 250, "up")                                      # 斜拖：垂直壓過水平
            h.touch(240, 650, "down")
            h.touch(240, 450, "move")
            h.touch(240, 450, "up")                                            # 往上滑（舊手勢）
            after = h.info()
            self.assertEqual((after["fg_id"], after["standby"]), ("standby", 1))
            for k in ("presents", "partial", "full", "fb_sha"):
                self.assertEqual(after[k], before[k], k)                       # 全部吃掉、不重畫

    def test_standby_slider_goes_back_and_swallows_the_rest_of_the_contact(self):
        with self.host() as h:
            self.standby_in(h)
            self.slide(h)
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("t_hello", 0))
            self.assertFalse(h.log_has("touch"))                               # 解鎖的那一下接觸不送給 app（含放開之後的 tap）
            h.touch(100, 100)                                                  # 滑動沒有 tap：下一下觸控就是新的，照常送給 app
            self.assertTrue(h.log_has("touch tap 100 100"))

    def test_standby_slider_unlocks_while_the_finger_is_still_down(self):
        with self.host() as h:
            self.standby_in(h)
            h.touch(KNOB, MID, "down")
            h.touch(200, MID, "move")
            self.assertEqual(h.info()["standby"], 1)
            h.touch(370, MID, "move")                                          # 拖過 80%：還沒放開就解鎖
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("t_hello", 0))
            h.touch(440, MID, "move")
            h.touch(440, MID, "up")
            self.assertFalse(h.log_has("touch"))                               # 其餘的 move、up 吃掉
            h.touch(100, 100)
            self.assertTrue(h.log_has("touch tap 100 100"))

    def test_standby_slider_with_lost_down_still_unlocks(self):
        with self.host() as h:
            self.standby_in(h)
            self.slide(h, down=False)
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("t_hello", 0))

    def test_a_slide_whose_first_points_were_not_seen_still_unlocks(self):
        """light sleep 被觸控叫醒：從手指碰到到晶片第一次讀得到座標之間已經滑了一段，系統看到的第一個點在軌道中段，一次拖動就解鎖，不必滑兩次。"""
        with self.host() as h:
            self.standby_in(h)
            self.slide(h, x0=200, x1=440, down=False)                          # 沒有 down，第一個 move 在軌道的 50% 附近
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("t_hello", 0))
            self.assertFalse(h.log_has("touch"))
            h.touch(100, 100)                                                  # 之後一切照常，沒有殘留的吃掉狀態
            self.assertTrue(h.log_has("touch tap 100 100"))

    def test_a_wake_contact_that_is_only_a_tap_stays_in_standby_and_leaves_nothing_behind(self):
        with self.host() as h:
            self.standby_in(h)
            h.touch(100, 100, "down")
            h.touch(100, 100, "up")
            h.touch(100, 100, "tap")
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("standby", 1))
            h.cmd("power_click")                                               # the power key (the power loop asks the system layer) unlocks
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("t_hello", 0))
            h.touch(100, 100)
            self.assertTrue(h.log_has("touch tap 100 100"))                    # 沒有吃掉旗標留下：第一下觸控不會被吃

    def locked(self, h):
        return (h.info()["fg_id"], h.info()["standby"], h.lock()["state"])

    def test_power_key_right_after_a_slider_unlock_locks(self):
        """The press reads the lock state when it is handled, so the unlock that was just done cannot hide behind a stale answer."""
        with self.host() as h:
            self.standby_in(h)
            self.slide(h)
            self.assertEqual(self.locked(h), ("t_hello", 0, 0))
            h.cmd("power_click")
            self.assertEqual(self.locked(h), ("standby", 1, 2))
            h.cmd("power_click")
            self.assertEqual(self.locked(h), ("t_hello", 0, 0))                   # and back to the page that was in front

    def test_power_key_right_after_a_power_key_unlock_locks(self):
        with self.host() as h:
            self.standby_in(h)
            h.cmd("post_power_click")                                             # the unlock is queued, not handled yet
            h.cmd("post_power_click")                                             # the second press arrives before the first was handled
            h.cmd("step 0")
            self.assertEqual(self.locked(h), ("standby", 1, 2))                   # unlock, then lock: in the order of the presses
            h.cmd("power_click")
            self.assertEqual(self.locked(h), ("t_hello", 0, 0))

    def test_two_quick_presses_lock_then_unlock(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            h.cmd("post_power_click")
            h.cmd("post_power_click")
            h.cmd("step 0")
            self.assertEqual(self.locked(h), ("t_hello", 0, 0))
            h.cmd("post_power_click")                                             # an odd number of presses ends locked, an even number ends as it began
            h.cmd("post_power_click")
            h.cmd("post_power_click")
            h.cmd("step 0")
            self.assertEqual(self.locked(h), ("standby", 1, 2))

    def test_power_key_while_the_lock_screen_is_still_being_drawn_unlocks(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            h.cmd("post_lock_request")                                            # asked for, not drawn
            self.assertEqual(h.lock()["state"], 1)
            h.cmd("post_power_click")                                             # the press that comes while it is pending
            h.cmd("step 0")
            self.assertEqual(self.locked(h), ("t_hello", 0, 0))                   # unlock, back to the page
            self.assertEqual(h.lock()["saved"], 0)

    def test_power_key_locks_while_an_app_keeps_the_device_awake(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_life")
            h.touch(100, 100)                                                     # the app asks to keep the device awake
            self.assertEqual(h.info()["keep_awake"], 1)
            h.cmd("power_click")
            self.assertEqual(self.locked(h), ("standby", 1, 2))                   # keep_awake only stops the policy from sleeping, it is not a veto on the user
            self.assertEqual(h.info()["keep_awake"], 0)
            h.cmd("power_click")
            self.assertEqual(h.info()["fg_id"], "t_life")

    def test_the_idle_lock_request_and_a_power_press_do_not_double_lock(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            h.cmd("post_lock_request")
            h.cmd("post_lock_request")                                            # a repeated request is not queued again
            n0 = h.info()["launches"]
            h.cmd("step 0")
            self.assertEqual(self.locked(h), ("standby", 1, 2))
            self.assertEqual(h.info()["launches"] - n0, 1)

    def test_the_system_layer_is_the_only_owner_of_the_lock(self):
        """電源迴圈問、不自己記：請求中（待機頁還沒畫好）、鎖著、沒鎖三種答案；重複請求不重複投遞；鎖定開始的時間在請求的那一刻。"""
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            self.assertEqual(h.lock()["state"], 0)
            h.cmd("step 1500")
            n0 = h.info()["launches"]
            h.cmd("post_lock_request")                                           # 只投遞、還沒處理（電源迴圈的呼叫就是這樣）
            lk = h.lock()
            self.assertEqual(lk["state"], 1)                                   # 請求一投遞就不是「沒鎖」：電源迴圈不能在待機頁畫好之前睡
            h.cmd("post_lock_request")                                           # 重複請求：不重複投遞
            h.cmd("step 0")
            lk2 = h.lock()
            self.assertEqual((lk2["state"], lk2["saved"], lk2["since"]), (2, 1, lk["since"]))      # 存給重開機規則；開始時間是請求的那一刻
            self.assertEqual(h.info()["launches"] - n0, 1)                     # 只開了一次待機頁
            h.cmd("step 5000")
            h.cmd("lock_request")
            self.assertEqual(h.lock()["since"], lk["since"])                   # 已經鎖著再請求：開始時間不變
            h.key("right")                                                     # a key does not unlock
            self.assertEqual(h.lock()["state"], 2)
            h.cmd("power_click")                                               # the power key does
            lk3 = h.lock()
            self.assertEqual((lk3["state"], lk3["saved"]), (0, 0))

    def boot_as(self, h, kind, saved=None):
        h.cmd("boot " + kind)
        if saved is not None:
            h.cmd("lock_saved %d" % saved)
        h.reboot()
        return h.info()

    def test_boot_rule_is_a_pure_table(self):
        """ew_boot_locked：只有兩種例外不鎖——斷電後上電、重開機之前就沒鎖的軟體重開機；其餘（深睡、當機、不明、鎖著時重開機、鎖定狀態不可信）一律鎖。"""
        import ctypes
        from tests.support import build
        L = ctypes.CDLL(str(build("build/libew_power.so")))
        L.ew_boot_locked.argtypes = [ctypes.c_int, ctypes.c_int]
        UNKNOWN, POWER_ON, SOFTWARE, DEEP_SLEEP, CRASH = range(5)
        table = {
            (POWER_ON, -1): 0, (POWER_ON, 0): 0, (POWER_ON, 1): 0,            # 使用者關機後第一次開機：不鎖，不看之前的狀態
            (SOFTWARE, 0): 0,                                                   # 韌體更新的重開機：更新前沒鎖才不鎖
            (SOFTWARE, 1): 1, (SOFTWARE, -1): 1,                                # 鎖著的時候重開機、或鎖定狀態不可信：鎖
        }
        for kind in (DEEP_SLEEP, CRASH, UNKNOWN):
            for saved in (-1, 0, 1):
                table[(kind, saved)] = 1                                        # 深睡醒來、當機、不明：不管之前怎樣，一律鎖
        for (kind, saved), want in table.items():
            self.assertEqual(L.ew_boot_locked(kind, saved), want, (kind, saved))

    def test_boot_after_power_on_goes_to_home(self):
        with self.host() as h:
            inf = self.boot_as(h, "power_on")
            self.assertEqual((inf["fg_id"], inf["standby"]), ("home", 0))
            self.assertEqual(h.lock()["state"], 0)

    def test_deep_sleep_wake_and_crash_boot_locked_without_drawing_home_first(self):
        for kind in ("deep_sleep", "crash", "unknown"):
            with self.subTest(kind=kind), self.host() as h:
                h.cmd("start")
                n_presents = h.info()["presents"]
                inf = self.boot_as(h, kind, saved=0)                            # 就算重開機前沒鎖，也鎖
                self.assertEqual((inf["fg_id"], inf["standby"]), ("standby", 1), kind)
                self.assertEqual(h.lock()["state"], 2)
                self.assertEqual(h.lock()["saved"], 1)
                self.assertFalse(h.log_has("home"), "首頁不先畫一次再鎖")

    def test_software_restart_keeps_the_lock_state_it_had(self):
        with self.host() as h:
            self.standby_in(h)                                                  # 鎖著
            inf = self.boot_as(h, "software")                                   # 平台存的狀態是 1
            self.assertEqual((inf["fg_id"], inf["standby"]), ("standby", 1))
            h.cmd("boot software")
            h.cmd("power_click")                                                # unlock by the power key (stores 0)
            inf = self.boot_as(h, "software")
            self.assertEqual((inf["fg_id"], inf["standby"]), ("home", 0))       # 沒鎖時重開機（韌體更新）：不鎖

    def test_a_boot_that_lands_locked_unlocks_with_the_slider_and_goes_home(self):
        with self.host() as h:
            self.boot_as(h, "deep_sleep")
            self.slide(h)
            inf = h.info()
            self.assertEqual((inf["fg_id"], inf["standby"]), ("home", 0))
            self.assertEqual(h.lock()["saved"], 0)

    def test_a_locked_boot_is_released_by_the_power_key_and_by_no_other_key(self):
        with self.host() as h:
            self.boot_as(h, "crash")
            for k in ("left", "middle", "right", "vol_up", "vol_down", "side"):
                h.key(k)
            self.assertEqual(h.info()["standby"], 1)
            h.cmd("power_click")
            self.assertEqual(h.info()["standby"], 0)

    def test_the_slider_unlock_clears_the_lock(self):
        with self.host() as h:
            self.standby_in(h)
            self.assertEqual(h.lock()["state"], 2)
            self.slide(h)
            self.assertEqual(h.lock()["state"], 0)

    def test_standby_slider_restores_remote_foreground(self):
        with self.host() as h:
            h.cmd("start")
            scene = {"background": "white", "elements": [{"kind": "rect", "x": 20, "y": 20, "w": 200, "h": 80, "color": "black", "filled": True}]}
            h.cmd("remote_show " + cbor.dumps(scene).hex())
            h.cmd("launch ~remote")
            self.assertEqual((h.info()["fg_kind"], h.info()["fg_id"]), (2, "~remote"))
            h.cmd("lock_request")
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("standby", 1))
            h.touch(KNOB, MID)
            self.assertEqual(h.info()["standby"], 1)                           # 輕點不解鎖
            self.slide(h)
            inf = h.info()
            self.assertEqual((inf["fg_kind"], inf["fg_id"], inf["standby"]), (2, "~remote", 0))

    KEYS = ("left", "middle", "right", "vol_up", "vol_down", "side")      # the bottom keys 1 to 3, the volume keys 5 and 6, the side key 4

    def test_every_key_is_ignored_while_locked_whatever_the_press(self):
        """Keys 1 to 6, each as down, up, click and long: the device stays locked, nothing is drawn, nothing is queued for the app that comes back."""
        with self.host() as h:
            self.standby_in(h)
            before = h.info()
            for k in self.KEYS:
                for code in ("down", "up", "click", "long"):
                    h.key(k, code)
                    after = h.info()
                    self.assertEqual((after["fg_id"], after["standby"], h.lock()["state"]), ("standby", 1, 2), (k, code))
                    for f in ("presents", "partial", "full", "fb_sha", "launches"):
                        self.assertEqual(after[f], before[f], (k, code, f))
            self.assertFalse(h.log_has("next "))
            self.assertFalse(h.log_has("side "))

    def test_a_key_pressed_while_the_lock_is_still_being_drawn_is_ignored_too(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            h.cmd("post_lock_request")                                           # requested, not drawn yet
            for k in self.KEYS:
                h.key(k)
            h.cmd("step 0")
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("standby", 1))
            self.assertFalse(h.log_has("next "))

    def test_the_left_key_while_locked_does_not_leave_a_home_request_behind(self):
        """The HOME key aborts the running app at the moment it is posted; while locked it is dropped before that, so it cannot take the device home after the unlock either."""
        with self.host() as h:
            self.standby_in(h)
            h.key("left")
            h.key("left", "long")
            h.cmd("power_click")
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("t_hello", 0))
            h.step(1000)
            self.assertEqual(h.info()["fg_id"], "t_hello")

    def test_the_power_key_unlocks_back_to_the_previous_page_and_the_keys_work_again(self):
        with self.host() as h:
            self.standby_in(h)
            h.key("right")                                                     # ignored
            self.assertFalse(h.log_has("next "))
            h.cmd("power_click")                                               # the power key: the power loop asks, the system layer unlocks
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("t_hello", 0))
            h.key("right")
            self.assertTrue(h.log_has("next click"))                           # the key reaches the app again
            h.key("left")
            self.assertEqual(h.info()["fg_id"], "home")                        # and the home key goes home again

    def test_the_slider_unlocks_and_the_keys_work_again_afterwards(self):
        with self.host() as h:
            self.standby_in(h)
            self.slide(h)
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("t_hello", 0))
            h.key("right")
            self.assertTrue(h.log_has("next click"))

    def test_taps_outside_the_slider_do_nothing_and_draw_nothing(self):
        with self.host() as h:
            self.standby_in(h)
            before = h.info()
            for x, y in ((100, 100), (240, 400), (440, 740), (30, 700), (240, 600), (240, 640), (460, 700), (KNOB, MID - 100)):
                h.touch(x, y, "down")
                h.touch(x, y, "up")
                h.touch(x, y, "tap")
            after = h.info()
            self.assertEqual((after["fg_id"], after["standby"]), ("standby", 1))
            for f in ("presents", "partial", "full", "fb_sha", "launches"):
                self.assertEqual(after[f], before[f], f)

    def test_the_wake_press_unlocks_but_never_locks(self):
        """The key that woke the CPU from light sleep: unlock if locked, nothing when it is not (it never toggles)."""
        with self.host() as h:
            h.cmd("start")
            h.cmd("power_wake")
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("home", 0))
            h.cmd("timer_wake")
            self.assertEqual(h.info()["fg_id"], "home")
            self.standby_in(h)
            h.cmd("power_wake")
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("t_hello", 0))

    def test_notify_badge_count_and_mark_read(self):
        with self.host(shots=True) as h:
            h.cmd("start")
            quiet = image(h)
            h.cmd("notify update 系統有新版")
            h.cmd("notify info 另一則")
            self.assertEqual(h.info()["notify_unread"], 2)
            h.key("left")                                    # 回首頁重畫
            self.assertNotEqual(crop(image(h), (300, 0, 180, 38)), crop(quiet, (300, 0, 180, 38)))   # 鈴鐺旁有數字
            h.key("left", "long")                            # 左鍵長按＝首頁的通知那一片
            self.assertEqual((h.info()["fg_id"], panel(h)[0]), ("home", "notify"))
            h.touch(390, 76)                                 # 全部看過了（標題列右邊）
            self.assertEqual(h.info()["notify_unread"], 0)

    def test_tap_settings_button_opens_settings_in_one_tap(self):
        """首頁標題列右端的「設定」按鈕：一下就開設定（不用繞 App）；範圍至少 64x48，不蓋到鈴鐺和標題。"""
        with self.host() as h:
            h.cmd("start")
            for x, y in ((412, 76), (370, 54), (456, 98)):               # 按鈕中心與兩個角落
                h.cmd("launch home")
                h.touch(x, y)
                self.assertEqual(h.info()["fg_id"], "settings", (x, y))
            h.cmd("launch home")
            h.touch(*BELL)                                               # 鈴鐺是換到通知那一片
            self.assertEqual((h.info()["fg_id"], panel(h)[0]), ("home", "notify"))
            h.cmd("launch home")
            h.touch(100, 120)                                            # 日期那一行不是按鈕
            self.assertEqual((h.info()["fg_id"], panel(h)[0]), ("home", "home"))

    def test_settings_button_only_exists_on_the_home_panel(self):
        with self.host() as h:
            h.cmd("start")
            h.touch(*TITLE["apps"])
            h.touch(412, 76)                                             # App 那一片沒有這顆按鈕
            self.assertEqual(h.info()["fg_id"], "home")

    def test_settings_button_is_drawn_without_touching_the_day_bar_or_the_widgets(self):
        with self.host(shots=True) as h:
            h.cmd("start")
            im = image(h)
            self.assertGreater(black(im, (364, 52, 96, 48)), 150)       # 框與字
            self.assertEqual(black(im, (340, 39, 140, 8)), 0)           # 和狀態列的粗線之間留白
            self.assertEqual(black(im, (340, 101, 140, 6)), 0)          # 和下面的內容之間留白

    def test_notify_post_is_for_the_system_only(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("notify bogus x")
            self.assertEqual(h.info()["notify_unread"], 0)   # 不認識的種類不收
            for i in range(20):
                h.cmd("notify info n%d" % i)
            self.assertEqual(h.info()["notify_unread"], 16)  # 最多留 16 則


class Screens(unittest.TestCase):
    """每一頁的畫面回歸（參考圖人工檢視過才存）。"""

    def setUp(self):
        self.kv = fresh_kv()
        self.addCleanup(shutil.rmtree, self.kv, True)

    def host(self):
        return SysHost("--kv", str(self.kv), shots=True)

    def full(self, h):
        ext(h, "publish", remote_args("home-status", "家裡現況", "wide", [
            mask("家裡現況", 16, 14, 10), mask("客廳 23.5° 48%", 28, 14, 36), mask("清淨機 開　燈 全關", 16, 14, 76)], 110))
        ext(h, "publish", remote_args("countdown", "倒數日", "small", [
            mask("倒數日", 16, 14, 10), mask("跨年 38 天", 28, 14, 34)]))

    def test_home_default(self):
        with self.host() as h:
            h.cmd("start")
            same_as_ref(self, image(h), "home-default")

    def test_home_with_widgets(self):
        with self.host() as h:
            h.cmd("start")
            self.full(h)
            h.cmd("hub up")
            h.step(25000)                                    # 隔 20 秒以上，回首頁前「本機」才會重新發布
            h.key("left")
            same_as_ref(self, image(h), "home")

    def test_home_remote_offline(self):
        with self.host() as h:
            h.cmd("start")
            self.full(h)
            h.key("left")
            same_as_ref(self, image(h), "home-offline")

    def test_applist(self):
        with self.host() as h:
            h.cmd("start")
            h.key("right")
            self.assertEqual(panel(h)[0], "apps")
            same_as_ref(self, image(h), "applist")

    def test_about(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("launch about")
            same_as_ref(self, image(h), "about")

    def test_standby(self):
        with self.host() as h:
            h.cmd("start")
            self.full(h)
            h.cmd("hub up")
            h.cmd("lock_request")
            same_as_ref(self, image(h), "standby")

    def test_standby_clock_paused(self):
        """The lock screen as it is just before a deep sleep: the time is --:--, everything else as it was."""
        with self.host() as h:
            h.cmd("start")
            self.full(h)
            h.cmd("hub up")
            h.cmd("lock_request")
            h.cmd("lock_pause 1")
            same_as_ref(self, image(h), "standby-paused")

    def test_notify_with_items(self):
        with self.host() as h:
            h.cmd("start")
            h.cmd("notify update 系統有新版 v0.2.7")
            h.cmd("notify info 圖片貼上功能已上線")
            h.key("left", "long")
            self.assertEqual(panel(h)[0], "notify")
            same_as_ref(self, image(h), "notify")

    def test_notify_empty(self):
        with self.host() as h:
            h.cmd("start")
            h.key("left", "long")
            same_as_ref(self, image(h), "notify-empty")

    def test_homeedit(self):
        with self.host() as h:
            h.cmd("start")
            self.full(h)
            h.cmd("launch homeedit")
            same_as_ref(self, image(h), "homeedit")

    def test_screens_never_show_ids_or_utc(self):
        for p in sorted((ROOT / "firmware" / "sysapps").rglob("*.lua")):
            text = p.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"UTC|node_id|boot_id|hostname", p.name)


class Contract(unittest.TestCase):
    def test_widget_and_notify_are_in_the_contract_and_board(self):
        import contract
        import tomllib
        c = contract.load()["capabilities"]
        self.assertEqual(set(c["ui.widget"]["methods"]), {"publish", "clear", "list", "get", "place", "reset"})
        self.assertEqual(set(c["sys.notify"]["methods"]), {"list", "count", "mark_read", "post", "clear"})
        with open(ROOT / "boards" / "metalio-e-ink4.toml", "rb") as f:
            board = tomllib.load(f)
        self.assertIn("ui.widget", [d["kind"] for d in board["capability"]])

    def test_app_toml_widget_section_is_read_and_checked(self):
        from hub.apphost import AppError, load_widget
        self.assertEqual(load_widget(None), None)
        self.assertEqual(load_widget({"sizes": ["small", "wide"]}), {"sizes": ["small", "wide"], "pass": False})
        for bad in ({"sizes": []}, {"sizes": ["huge"]}, {"sizes": ["small", "small"]}, {"sizes": ["small"], "x": 1}, {"sizes": ["small"], "pass": 1}, "x"):
            with self.assertRaises(AppError):
                load_widget(bad)

    def test_the_manifest_carries_widget_sizes(self):
        """The built-in apps are embedded as their compiled manifest (runtime/app_manifest.py): the widget sizes, the pass flag and the icon are in it."""
        from contract import cbor
        from tools import embed_sysapps
        apps = embed_sysapps.load_apps([str(ROOT / "firmware" / "sysapps")])
        from runtime import app_manifest
        m = cbor.loads(app_manifest.manifest(apps["about"], apps["about"]["files"]))
        self.assertEqual(m["widget"], {"sizes": 1, "pass": True})        # small, pass
        self.assertEqual(m["decls"], [])
        self.assertEqual(len(m["icon"]), 288)

    def test_rescue_image_does_not_carry_the_system_apps(self):
        text = (ROOT / "firmware" / "idf" / "metalio" / "main" / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn("if(CONFIG_EW_RESCUE_IMAGE)", text)
        rescue_branch = text.split("if(CONFIG_EW_RESCUE_IMAGE)")[1].split("else()")[0]
        self.assertNotIn("sysapps", rescue_branch)
        self.assertNotIn("ew_system", rescue_branch)


if __name__ == "__main__":
    unittest.main()
