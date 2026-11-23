"""工作台首頁的資訊架構：裝置分真機／模擬板／服務能力三區、目前場地、服務卡的白話、「正在畫」的統一講法。
規則寫在 workbench/static/ia.js（純函式，瀏覽器和這裡的 node 跑同一份）；沒有 node 就略過。"""
import json
import shutil
import subprocess
import unittest

from tests.support import ROOT
from workbench import labels

STATIC = ROOT / "workbench" / "static"
NODE = shutil.which("node")


def cap(kind, id_=None):
    return {"id": id_ or kind, "kind": kind, "kind_zh": labels.kind_zh(kind)}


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


def js(expr, **data):
    """在 node 裡載入 ia.js，把 data 當全域變數，回傳 expr 的 JSON 結果。"""
    prog = "const IA = require(%s); const D = %s; process.stdout.write(JSON.stringify((%s)));" % (
        json.dumps(str(STATIC / "ia.js")), json.dumps(data), expr)
    r = subprocess.run([NODE, "-e", prog], capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


@unittest.skipIf(NODE is None, "這台沒有 node")
class DeviceSectionTests(unittest.TestCase):
    def test_one_of_each_kind_lands_in_its_own_section(self):
        nodes = [service_node(), screen_node("epaper", "sim"), screen_node("badge", "real")]
        got = js("IA.sections(D.nodes).map(s => [s.key, s.title, s.nodes.map(n => n.name)])", nodes=nodes)
        self.assertEqual(got, [["real", "真機", ["badge"]], ["sim", "模擬板", ["epaper"]], ["service", "服務能力", ["host"]]])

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

    def test_titles_carry_the_count_and_order_inside_a_section_is_kept(self):
        nodes = [screen_node("c6", "sim"), service_node("svc1"), screen_node("epaper", "sim"), service_node("svc2")]
        got = js("IA.sections(D.nodes).map(s => [s.label, s.nodes.map(n => n.name)])", nodes=nodes)
        self.assertEqual(got, [["模擬板（2）", ["c6", "epaper"]], ["服務能力（2）", ["svc1", "svc2"]]])

    def test_regrouping_follows_state_changes(self):
        # SSE 之後同一個節點換了狀態（例如服務能力裝上螢幕、模擬板換成真機）要跟著搬家
        before = [screen_node("x", "sim")]
        after = [screen_node("x", "real")]
        self.assertEqual(js("IA.sections(D.a).map(s => s.key)", a=before), ["sim"])
        self.assertEqual(js("IA.sections(D.a).map(s => s.key)", a=after), ["real"])


@unittest.skipIf(NODE is None, "這台沒有 node")
class VenueTests(unittest.TestCase):
    def test_deploy_attached_and_own_hub(self):
        self.assertEqual(js("IA.venue(D.h)", h={"deploy": True, "mode": "own"}),
                         {"key": "deploy", "label": "正式場", "text": "目前場地：正式場"})
        self.assertEqual(js("IA.venue(D.h)", h={"deploy": False, "mode": "attached"}),
                         {"key": "attached", "label": "現有的 Hub", "text": "目前場地：現有的 Hub"})
        self.assertEqual(js("IA.venue(D.h)", h={"deploy": False, "mode": "own"}),
                         {"key": "sim", "label": "模擬場", "text": "目前場地：模擬場"})

    def test_deploy_wins_over_attached_and_missing_fields_mean_sim(self):
        self.assertEqual(js("IA.venue(D.h).key", h={"deploy": True, "mode": "attached"}), "deploy")
        self.assertEqual(js("IA.venue(D.h).key", h={}), "sim")


@unittest.skipIf(NODE is None, "這台沒有 node")
class ServiceCardTests(unittest.TestCase):
    def test_offline_service_explains_the_effect_in_plain_words(self):
        got = js("IA.serviceInfo(D.n)", n=service_node(online=False))
        self.assertEqual(got["provides"], "中文點陣化、照片資料夾")
        self.assertEqual(got["status"], "離線中：用到它的 app 會暫時缺這個能力")
        self.assertNotIn("沒辦法操作", json.dumps(got, ensure_ascii=False))

    def test_online_service_just_says_what_it_offers(self):
        got = js("IA.serviceInfo(D.n)", n=service_node(online=True))
        self.assertEqual(got["status"], "在線")
        self.assertEqual(got["provides"], "中文點陣化、照片資料夾")

    def test_service_without_caps(self):
        self.assertEqual(js("IA.serviceInfo(D.n).provides", n=node("empty", "sim", [])), "沒有能力")

    def test_photo_library_has_a_chinese_name(self):
        self.assertEqual(labels.kind_zh("photo.library"), "照片資料夾")


@unittest.skipIf(NODE is None, "這台沒有 node")
class DrawingWordingTests(unittest.TestCase):
    def test_one_sentence_pattern_for_who_is_drawing_on_what(self):
        self.assertEqual(js("IA.drawing(['comfort'])"), "正在畫：comfort")
        self.assertEqual(js("IA.drawing(['epaper', 'c6'])"), "正在畫：epaper、c6")

    def test_app_and_card_use_the_same_helper_and_no_second_wording(self):
        app = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("IA.drawing(", app)
        self.assertNotIn("畫的'", app.split("function screenMeta")[1].split("}\n")[0])       # 卡片不再寫「由 x 畫的」
        self.assertNotIn("'螢幕：'", app)                                                    # 小專案頁不再寫「螢幕：…」
        self.assertIn('/ia.js', (STATIC / "index.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
