"""weave.layout.icon_grid：16 格 4x4 的圖示格（代號小字＋數字中字，用光打紅 X、快重置代號變紅加 !）。"""
import unittest

import contract
from tests.test_runtime import SPEC_E, RuntimeCase, cap
from tests.test_runtime_barlist import lua_lit

ROWS16 = [
    {"short": "GE1D", "value_text": "92%", "level": "bad", "soon": True},
    {"short": "WOWK", "value_text": "88%", "level": "ok", "soon": True},
    {"short": "CL1D", "value_text": "66%", "level": "ok", "soon": True},
    {"short": "CLWK", "value_text": "40%", "level": "ok"},
    {"short": "CL5H", "value_text": "35%", "level": "ok"},
    {"short": "COMO", "value_text": "15%", "level": "ok"},
    {"short": "WO5H", "value_text": "10%", "level": "ok"},
    {"short": "MU5H", "value_text": "57%", "level": "ok"},
    {"short": "MUWK", "value_text": "0%", "level": "ok"},
    {"short": "WOWK2", "value_text": "34%", "level": "ok"},
    {"short": "ANWK", "value_text": "99%", "level": "bad"},
    {"short": "ANWK2", "value_text": "X", "level": "bad"},
    {"short": "CXMO", "value_text": "X", "level": "bad"},
    {"short": "GRWK", "value_text": "X", "level": "bad"},
    {"short": "KI", "value_text": "?"},
    {"short": "CLAU", "value_text": "?"},
]



class IconGridTests(RuntimeCase):
    def run_layout(self, specs, calls):
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(i + 1, "display.scene", methods={"show": ["scene"]}, spec=sp) for i, sp in enumerate(specs)]}}
        script = '''local weave = require "weave"
          for _, s in ipairs(weave.need("s")) do
            local scene, shown = %s
            weave.log(shown)
            s:show(scene)
          end''' % calls
        r = self.rt(script, init={"needs": needs})
        out = []
        for _ in specs:
            m = r.recv_until("call")
            r.send({"op": "reply", "id": m["id"], "ok": True, "result": {"ok": True}})
            out.append((specs[m["handle"] - 1], contract.checker(lenient=True).check("Scene", m["args"]["scene"])))
        return out

    def rows_lua(self, rows):
        parts = []
        for r in rows:
            d = {k: v for k, v in r.items() if v is not None}
            parts.append(lua_lit(d))
        return "{" + ",".join(parts) + "}"

    def capacity(self, spec, rows):
        r = self.rt('''local weave = require "weave"
          local s = weave.need("s")[1]
          weave.log(weave.layout.icon_grid_capacity(s.spec, { rows = %s }))''' % self.rows_lua(rows),
                    init={"needs": {"s": {"count": "all", "optional": False,
                                           "caps": [cap(1, "display.scene", methods={"show": ["scene"]}, spec=spec)]}}})
        return int(r.logs(1)[0])

    def test_16_rows_fit_4_columns_on_epaper(self):
        self.assertEqual(self.capacity(dict(SPEC_E), ROWS16), 16)

    def test_more_rows_than_fit_are_dropped_from_the_end(self):
        many = [dict(ROWS16[0], short="R%d" % i) for i in range(30)]
        self.assertLess(self.capacity(dict(SPEC_E), many), 30)

    def test_render_tags_values_and_dividers(self):
        ((spec, raw),) = self.run_layout([SPEC_E], "weave.layout.icon_grid(s.spec, { title = 'AI', rows = %s })"
                                         % self.rows_lua(ROWS16))
        res, scene = contract.checker(lenient=True).check("Scene", raw), raw
        self.assertTrue(scene and True)
        from scene.binding import lib as scene_lib
        ok = scene_lib().validate(spec, scene)
        self.assertTrue(ok.ok, ok.message)
        texts = {e["text"]: e["color"] for e in scene["elements"] if e["kind"] == "text"}
        self.assertEqual(texts["GE1D!"], "red")          # soon 的代號變紅加 !
        self.assertEqual(texts["92%"], "red")            # bad 用紅字
        self.assertEqual(texts["40%"], "black")          # 黃字不上白底
        self.assertEqual(texts["X"], "red")
        # 3 條垂直分隔線＋標題列＋16x2 格子＝元素上限內
        rects = [e for e in scene["elements"] if e["kind"] == "rect" and e.get("filled") and e["w"] == 1]
        self.assertEqual(len(rects), 3)
        self.assertLessEqual(len(scene["elements"]), spec["max_elements"])

    def test_separator_encodes_the_worst_level(self):
        def sep_color(rows):
            ((spec, raw),) = self.run_layout([SPEC_E], "weave.layout.icon_grid(s.spec, { title = 'AI', rows = %s })"
                                             % self.rows_lua(rows))
            bars = [e for e in raw["elements"] if e["kind"] == "rect" and e["w"] > 10]
            self.assertEqual(len(bars), 1)
            return bars[0]["color"]
        ok_rows = [dict(ROWS16[6], level="ok"), dict(ROWS16[7], level="ok")]
        self.assertEqual(sep_color(ok_rows), "black")                       # 都還好：黑
        self.assertEqual(sep_color([dict(ROWS16[1], level="warn")]), "yellow")   # 有快用完的：黃
        self.assertEqual(sep_color(ROWS16), "red")                                 # 有用光的：紅

    def test_empty_rows_do_not_emit_a_forest_of_dividers(self):
        ((spec, raw),) = self.run_layout([SPEC_E], "weave.layout.icon_grid(s.spec, { title = 'AI', rows = {} })")
        divs = [e for e in raw["elements"] if e["kind"] == "rect" and e["w"] == 1]
        self.assertEqual(divs, [])


if __name__ == "__main__":
    unittest.main()
