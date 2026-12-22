"""工作台首頁的資訊架構：裝置分實體／模擬／還沒加入／主機服務四區、Live 或 Simulated、服務卡的白話、「正在畫」的統一講法、能力合併。
規則寫在 workbench/static/ia.js（純函式，瀏覽器和這裡的 node 跑同一份）；字從語言檔來；沒有 node 就略過。"""
import json
import shutil
import subprocess
import unittest

import i18n
from tests.support import ROOT
from workbench import labels

STATIC = ROOT / "workbench" / "static"
NODE = shutil.which("node")


def cap(kind, id_=None):
    return {"id": id_ or kind, "kind": kind}


def node(name, mode, caps, screens=None, online=True, **kw):
    n = {"name": name, "board": "x", "board_name": "X", "mode": mode, "online": online, "removable": False,
         "screens": screens if screens is not None else [], "buttons": [], "touches": [], "sensors": [], "caps": caps}
    n.update(kw)
    return n


def screen_node(name, mode, **kw):
    return node(name, mode, [cap("display.scene", "scene"), cap("input.button", "btn")],
                screens=[{"cap": "scene", "width": 200, "height": 200, "app": "comfort", "ver": 1}], **kw)


def service_node(name="host", online=False):
    return node(name, "sim", [cap("raster.text"), cap("photo.library")], online=online, board="host-services")


def js(expr, lang="en", **data):
    """在 node 裡載入 i18n.js（載入 lang 的語言檔）和 ia.js，把 data 當全域變數，回傳 expr 的 JSON 結果。"""
    prog = "const I = require(%s); I.load(%s, %s); const IA = require(%s); const D = %s; process.stdout.write(JSON.stringify((%s)));" % (
        json.dumps(str(STATIC / "i18n.js")), json.dumps(lang), json.dumps(i18n.catalog(lang)), json.dumps(str(STATIC / "ia.js")), json.dumps(data), expr)
    r = subprocess.run([NODE, "-"], input=prog, capture_output=True, text=True)         # on stdin: the catalogs are too long for one argument
    if r.returncode != 0:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


@unittest.skipIf(NODE is None, "這台沒有 node")
class ScreenSizeTests(unittest.TestCase):
    """How large a device screen is drawn (IA.fitScreens): one rule for every page."""

    def fit(self, screens, avail, **opts):
        items = [{"w": w, "h": h, "availW": avail[0], "availH": avail[1]} for w, h in screens]
        return js("IA.fitScreens(D.items, D.opts)", items=items, opts=opts)

    def test_upright_and_lying_screens_side_by_side_have_one_scale_and_fit(self):
        for avail, dpr in (((500, 560), 1), ((500, 560), 2), ((300, 560), 3)):
            lying, upright = self.fit([(800, 480), (480, 800)], avail, dpr=dpr)
            self.assertAlmostEqual(lying["w"] / 800, upright["w"] / 480, places=3)
            self.assertAlmostEqual(lying["w"], upright["h"], places=1)                    # the same 800 dots are as long either way
            for s in (lying, upright):
                self.assertLessEqual(s["w"], avail[0])
                self.assertLessEqual(s["h"], avail[1])

    def test_never_larger_than_the_cap(self):
        self.assertEqual(self.fit([(200, 200)], (900, 900)), [{"w": 200, "h": 200, "sharp": True}])
        self.assertEqual(self.fit([(200, 200)], (900, 900), cap=2), [{"w": 400, "h": 400, "sharp": True}])

    def test_a_small_screen_beside_a_large_one_does_not_become_a_stamp(self):
        big, small = self.fit([(800, 480), (200, 200)], (300, 560), dpr=3)
        self.assertGreaterEqual(small["w"], 160 * .85)
        self.assertLess(small["w"], big["w"])

    def test_dots_are_sharp_at_a_whole_number_of_device_pixels_and_smooth_otherwise(self):
        self.assertEqual(self.fit([(480, 800)], (500, 430), dpr=2)[0], {"w": 240, "h": 400, "sharp": True})      # .5375 is close to one device pixel per dot
        self.assertFalse(self.fit([(480, 800)], (500, 560), dpr=2)[0]["sharp"])                               # .7 is not: smooth, and it keeps its size
        self.assertEqual(self.fit([(480, 800)], (500, 560), dpr=2)[0]["h"], 560)

    def test_a_space_that_is_not_there_yet_does_not_shrink_the_others(self):
        items = [{"w": 200, "h": 200, "availW": -20, "availH": 400}, {"w": 200, "h": 200, "availW": 400, "availH": 400}]
        self.assertEqual([s["w"] for s in js("IA.fitScreens(D.items)", items=items)], [0, 200])


@unittest.skipIf(NODE is None, "這台沒有 node")
class DeviceSectionTests(unittest.TestCase):
    def test_one_of_each_kind_lands_in_its_own_section(self):
        nodes = [service_node(), screen_node("epaper", "sim"), screen_node("badge", "real")]
        got = js("IA.sections(D.nodes).map(s => [s.key, s.title, s.nodes.map(n => n.name)])", nodes=nodes)
        self.assertEqual(got, [["real", "Physical devices", ["badge"]], ["sim", "Simulated devices", ["epaper"]], ["service", "Host services", ["host"]]])
        zh = js("IA.sections(D.nodes).map(s => s.title)", lang="zh-TW", nodes=nodes)
        self.assertEqual(zh, ["實體裝置", "模擬裝置", "主機服務"])

    def test_rule_uses_node_data_not_names(self):
        # 名字亂取也一樣：看有沒有螢幕（screens 非空或有 display.scene 能力）和 mode
        a = screen_node("host", "sim")                                    # 叫 host 但有螢幕
        b = service_node("epaper")                                        # 叫 epaper 但沒螢幕
        c = node("zzz", "real", [cap("display.scene", "scene")])          # 離線的真機：screens 空、只剩能力清單
        got = js("D.nodes.map(IA.classify)", nodes=[a, b, c])
        self.assertEqual(got, ["sim", "service", "real"])

    def test_empty_sections_are_not_shown(self):
        got = js("IA.sections(D.nodes).map(s => s.key)", nodes=[screen_node("epaper", "sim"), screen_node("c6", "sim")])
        self.assertEqual(got, ["sim"])
        self.assertEqual(js("IA.sections([])"), [])

    def test_a_device_the_live_hub_sees_but_nobody_added_gets_its_own_section(self):
        pending = screen_node("metalio-1", "real", deploy={"kind": "unknown"})
        added = screen_node("badge", "real", deploy={"kind": "device"})
        self.assertEqual(js("D.n.map(IA.classify)", n=[pending, added]), ["pending", "real"])
        got = js("IA.sections(D.n).map(s => [s.key, s.title])", n=[added, pending])
        self.assertEqual(got, [["real", "Physical devices"], ["pending", "Devices not added yet"]])
        self.assertEqual(js("IA.sections(D.n)[0].title", lang="zh-TW", n=[pending]), "還沒加入的裝置")
        plain = screen_node("badge", "real")                                         # a Hub that is not Live knows no kinds: nothing is "not added"
        self.assertEqual(js("IA.classify(D.n)", n=plain), "real")

    def test_titles_carry_the_count_and_order_inside_a_section_is_kept(self):
        nodes = [screen_node("c6", "sim"), service_node("svc1"), screen_node("epaper", "sim"), service_node("svc2")]
        got = js("IA.sections(D.nodes).map(s => [s.label, s.nodes.map(n => n.name)])", nodes=nodes)
        self.assertEqual(got, [["Simulated devices (2)", ["c6", "epaper"]], ["Host services (2)", ["svc1", "svc2"]]])

    def test_regrouping_follows_state_changes(self):
        # SSE 之後同一台裝置換了狀態（例如主機服務裝上螢幕、模擬裝置換成實體裝置）要跟著搬家
        before = [screen_node("x", "sim")]
        after = [screen_node("x", "real")]
        self.assertEqual(js("IA.sections(D.a).map(s => s.key)", a=before), ["sim"])
        self.assertEqual(js("IA.sections(D.a).map(s => s.key)", a=after), ["real"])


@unittest.skipIf(NODE is None, "這台沒有 node")
class VenueTests(unittest.TestCase):
    def test_live_hub_is_live_and_everything_else_is_simulated(self):
        self.assertEqual(js("IA.venue(D.h)", h={"deploy": True, "mode": "own"}), {"key": "live", "label": "Live"})
        self.assertEqual(js("IA.venue(D.h)", h={"deploy": False, "mode": "attached"}), {"key": "sim", "label": "Simulated"})
        self.assertEqual(js("IA.venue(D.h)", h={"deploy": False, "mode": "own"}), {"key": "sim", "label": "Simulated"})
        self.assertEqual(js("IA.venue(D.h)", lang="zh-TW", h={"deploy": True}), {"key": "live", "label": "線上"})
        self.assertEqual(js("IA.venue(D.h)", lang="zh-TW", h={}), {"key": "sim", "label": "模擬"})

    def test_deploy_wins_over_attached_and_missing_fields_mean_sim(self):
        self.assertEqual(js("IA.venue(D.h).key", h={"deploy": True, "mode": "attached"}), "live")
        self.assertEqual(js("IA.venue(D.h).key", h={}), "sim")

    def test_the_old_words_are_gone(self):
        text = json.dumps([js("IA.venue(D.h)", lang=l, h={"deploy": d}) for l in ("en", "zh-TW") for d in (True, False)], ensure_ascii=False)
        for old in ("正式場", "模擬場", "目前場地"):
            self.assertNotIn(old, text)


@unittest.skipIf(NODE is None, "這台沒有 node")
class ServiceCardTests(unittest.TestCase):
    def test_offline_service_explains_the_effect_in_plain_words(self):
        got = js("IA.serviceInfo(D.n)", n=service_node(online=False))
        self.assertEqual(got["provides"], "Text rendering, Photo folder")
        self.assertEqual(got["status"], "Offline: apps that use it miss this service for now")
        zh = js("IA.serviceInfo(D.n)", lang="zh-TW", n=service_node(online=False))
        self.assertEqual((zh["provides"], zh["status"]), ("中文點陣化、照片資料夾", "離線中：用到它的 App 暫時缺這個服務"))
        self.assertNotIn("沒辦法操作", json.dumps(zh, ensure_ascii=False))

    def test_online_service_just_says_what_it_offers(self):
        got = js("IA.serviceInfo(D.n)", n=service_node(online=True))
        self.assertEqual(got["status"], "Online")
        self.assertEqual(got["provides"], "Text rendering, Photo folder")

    def test_service_without_caps(self):
        self.assertEqual(js("IA.serviceInfo(D.n).provides", n=node("empty", "sim", [])), "Offers nothing")

    def test_kind_names_come_from_the_catalog(self):
        self.assertEqual(labels.kind_text("photo.library", "en"), "Photo folder")
        self.assertEqual(labels.kind_text("photo.library", "zh-TW"), "照片資料夾")
        self.assertEqual(labels.kind_text("sys.firmware", "en"), "Firmware update")
        self.assertEqual(labels.kind_text("no.such.kind", "en"), "no.such.kind")         # unknown kinds show as they are


@unittest.skipIf(NODE is None, "這台沒有 node")
class CapabilitySummaryTests(unittest.TestCase):
    E1002 = [cap("display.scene", "screen")] + [cap("input.button", "key%d" % i) for i in range(3)] + [
        cap("sense.temperature", "temp"), cap("sense.humidity", "humidity"), cap("sense.battery", "battery"), cap("actuator.led", "led"),
        cap("audio.tone", "buzzer"), cap("node.sleep", "sleep"), cap("sys.firmware", "fw"), cap("sys.log", "log")]

    def test_duplicates_merge_and_ids_stay_out_of_the_label(self):
        got = js("IA.summarizeCaps(D.c).map(g => g.label)", c=self.E1002)
        self.assertEqual(got, ["Screen", "3 buttons", "Temperature and humidity", "Battery", "LED", "Buzzer", "Sleep", "Firmware update"])
        zh = js("IA.summarizeCaps(D.c).map(g => g.label)", lang="zh-TW", c=self.E1002)
        self.assertEqual(zh, ["螢幕", "3 個按鈕", "溫濕度", "電量", "LED", "蜂鳴器", "睡眠", "韌體更新"])

    def test_internal_ids_are_kept_for_hover_and_the_detail_page(self):
        groups = js("IA.summarizeCaps(D.c)", c=self.E1002)
        self.assertEqual(next(g for g in groups if g["key"] == "input.button")["ids"], ["key0", "key1", "key2"])
        self.assertEqual(next(g for g in groups if g["key"] == "temp_humidity")["ids"], ["temp", "humidity"])
        self.assertNotIn("sys.log", [g["key"] for g in groups])                                 # diagnostics are not offered as a feature
        for g in groups:
            self.assertNotRegex(g["label"], r"node\.sleep|sys\.firmware|sys\.log")

    def test_lone_sensors_do_not_merge_and_a_single_button_is_not_plural(self):
        got = js("IA.summarizeCaps(D.c).map(g => g.label)", c=[cap("input.button", "b"), cap("sense.temperature", "t")])
        self.assertEqual(got, ["Button", "Temperature"])


@unittest.skipIf(NODE is None, "這台沒有 node")
class AppGroupTests(unittest.TestCase):
    """The App page: what comes where. What a card says comes from the row (hub/apptext.py); there is no table of apps in the page."""
    DEPS = [{"app": a, "title": t, "mark": t[0], "summary": "s", "state": s, "targets": [{"node": "n1"}, {"node": "n1"}]}
            for a, t, s in (("b", "Bee", "running"), ("s", "Sleepy", "waiting_wake"), ("a", "Ant", "running"), ("x", "Xylo", "faulted"), ("o", "Old", "stopped"))]

    def test_apps_that_need_care_come_first_and_are_counted(self):
        got = js("IA.appGroups(D).map(g => [g.key, g.bad, g.items.map(x => x.title + ':' + x.tone)])", deployments=self.DEPS, available=[{"id": "new", "version": None}, {"id": "ok", "version": "1"}])
        self.assertEqual(got, [["installed", 1, ["Xylo:bad", "Ant:on", "Bee:on", "Sleepy:idle", "Old:off"]], ["available", 0, ["new:off", "ok:off"]]])
        self.assertEqual(js("IA.appGroups(D).flatMap(g => g.items.map(x => x.state))", available=[{"id": "new", "version": None}, {"id": "ok", "version": "1"}]), ["no_version", "not_installed"])

    def test_a_row_without_words_is_shown_with_its_id_and_a_device_counts_once(self):
        x = js("IA.appGroups(D)[0].items[0]", deployments=[{"app": "room-temp", "state": "running", "targets": [{"node": "n1"}, {"node": "n1"}]}])
        self.assertEqual((x["title"], x["mark"], x["summary"], x["nodes"]), ("room-temp", "R", "", ["n1"]))

    def test_an_app_in_development_whose_picture_was_refused_needs_care_until_it_restarts(self):
        app = {"id": "a", "state": "running", "since": 10, "needs": []}
        tone = lambda t: js("IA.appGroups(D)[0].items[0].tone", apps=[dict(app, last_error={"t": t, "msg": "x"})])      # noqa: E731
        self.assertEqual((tone(12), tone(8)), ("bad", "on"))
        self.assertEqual(js("IA.appGroups(D)"), [])


@unittest.skipIf(NODE is None, "這台沒有 node")
class DrawingWordingTests(unittest.TestCase):
    def test_one_sentence_pattern_for_who_is_drawing_on_what(self):
        self.assertEqual(js("IA.drawing(['comfort'])"), "Showing: comfort")
        self.assertEqual(js("IA.drawing(['epaper', 'c6'])"), "Showing: epaper, c6")
        self.assertEqual(js("IA.drawing(['epaper', 'c6'])", lang="zh-TW"), "正在畫：epaper、c6")

    def test_app_and_card_use_the_same_helper_and_no_second_wording(self):
        app = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("IA.drawing(", app)
        self.assertNotIn("drawn by'", app.split("function screenMeta")[1].split("}\n")[0])       # 卡片不再寫「由 x 畫的」
        self.assertIn('/ia.js', (STATIC / "index.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
