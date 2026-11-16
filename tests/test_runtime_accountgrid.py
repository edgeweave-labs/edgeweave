"""weave.layout.account_grid：九宮格（每帳號一格：16x16 圖示＋百分比＋上下兩條無框 bar）。

上排是最短視窗、下排是最長的；warn 的 bar 用黃色（黃字不上白底，% 維持黑字）；分隔線照最嚴重的級距上色。
"""
import unittest

import contract
from tests.test_runtime import SPEC_E, RuntimeCase, cap


def cell_lua(account, up=None, lo=None, vt="?", vl="unknown", icon=True):
    parts = ["account='%s'" % account]
    if icon:
        parts.append("icon={w=16,h=16,bits=string.rep('\\1',32)}")
    if up is not None:
        parts.append("up={value=%s,level='%s'}" % up)
    if lo is not None:
        parts.append("lo={value=%s,level='%s'}" % lo)
    parts.append("value_text='%s'" % vt)
    parts.append("value_level='%s'" % vl)
    return "{" + ",".join(parts) + "}"


CELLS9 = [
    cell_lua("CODEX", lo=(100, "bad"), vt="100%", vl="bad"),
    cell_lua("CLAUDE", up=(35, "ok"), lo=(74, "warn"), vt="74%", vl="warn"),
    cell_lua("WORK", up=(10, "ok"), lo=(61, "ok"), vt="61%", vl="ok"),
    cell_lua("CLAUDE3", up=(22, "ok"), lo=(54, "ok"), vt="54%", vl="ok"),
    cell_lua("CLAUDE4", up=(3, "ok"), lo=(6, "ok"), vt="6%", vl="ok"),
    cell_lua("ANTI", up=(1, "ok"), lo=(100, "bad"), vt="100%", vl="bad"),
    cell_lua("GROK", lo=(100, "bad"), vt="100%", vl="bad"),
    cell_lua("MUSE", up=(40, "ok"), lo=(18, "ok"), vt="18%", vl="ok"),
    cell_lua("KIMI", icon=True),
]


class AccountGridTests(RuntimeCase):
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

    def capacity(self, spec, cells):
        r = self.rt('''local weave = require "weave"
          local s = weave.need("s")[1]
          weave.log(weave.layout.account_grid_capacity(s.spec, { cells = {%s} }))''' % ",".join(cells),
                    init={"needs": {"s": {"count": "all", "optional": False,
                                           "caps": [cap(1, "display.scene", methods={"show": ["scene"]}, spec=spec)]}}})
        return int(r.logs(1)[0])

    def test_nine_cells_fit_on_epaper(self):
        self.assertEqual(self.capacity(dict(SPEC_E), CELLS9), 9)

    def test_more_cells_than_elements_are_dropped_from_the_end(self):
        many = CELLS9 + [cell_lua("EXTRA%d" % i, lo=(10, "ok"), vt="10%", vl="ok") for i in range(3)]
        self.assertEqual(self.capacity(dict(SPEC_E), many), 9)   # (40-3)//4 格是元素上限

    def test_empty_cells_show_nothing(self):
        self.assertEqual(self.capacity(dict(SPEC_E), []), 0)

    def render(self, cells):
        ((spec, raw),) = self.run_layout(
            [SPEC_E], "weave.layout.account_grid(s.spec, { title = 'AI', cells = {%s} })" % ",".join(cells))
        res, scene = contract.checker(lenient=True).check("Scene", raw), raw
        self.assertTrue(scene and True)
        from scene.binding import lib as scene_lib
        ok = scene_lib().validate(spec, scene)
        self.assertTrue(ok.ok, ok.message)
        return scene

    def test_render_icons_values_and_bars(self):
        scene = self.render(CELLS9)
        els = scene["elements"]
        icons = [e for e in els if e["kind"] == "mask" and e["w"] == 16 and e["h"] == 16]
        self.assertEqual(len(icons), 9)                        # 每格一個圖示（含沒資料的 KIMI）
        texts = {e["text"]: e["color"] for e in els if e["kind"] == "text"}
        self.assertEqual(texts["100%"], "red")                # bad 用紅字
        self.assertEqual(texts["74%"], "black")               # 黃字不上白底，warn 的數字維持黑字
        self.assertIn("?", texts)                             # KIMI 沒資料
        bars = [e for e in els if e["kind"] == "rect" and e.get("filled") and e["h"] == 8]  # 分隔線 h==2 不算
        self.assertEqual(len(bars), 9 * 2 - 4)                # 每格兩條；單視窗 3 格＋KIMI 少 4 條
        by_color = {}
        for b in bars:
            by_color.setdefault(b["color"], 0)
            by_color[b["color"]] += 1
        self.assertGreater(by_color.get("yellow", 0), 0)      # 74% 那條是黃的
        self.assertGreater(by_color.get("red", 0), 0)         # 100% 的是紅的
        self.assertGreater(by_color.get("black", 0), 0)
        self.assertLessEqual(len(els), SPEC_E["max_elements"])

    def test_unknown_cell_has_icon_but_no_bars(self):
        scene = self.render([cell_lua("KIMI", icon=True)])
        els = scene["elements"]
        icons = [e for e in els if e["kind"] == "mask" and e["w"] == 16]
        self.assertEqual(len(icons), 1)
        bars = [e for e in els if e["kind"] == "rect" and e.get("filled") and e["h"] == 8]
        self.assertEqual(bars, [])
        texts = [e["text"] for e in els if e["kind"] == "text"]
        self.assertIn("?", texts)

    def test_separator_encodes_the_worst_level(self):
        def sep_color(cells):
            scene = self.render(cells)
            seps = [e for e in scene["elements"] if e["kind"] == "rect" and e["h"] == 2 and e["w"] > 10]
            self.assertEqual(len(seps), 1)
            return seps[0]["color"]
        ok_cells = [cell_lua("WORK", up=(10, "ok"), lo=(61, "ok"), vt="61%", vl="ok")]
        self.assertEqual(sep_color(ok_cells), "black")        # 都還好：黑
        warn_cells = [cell_lua("CLAUDE", up=(35, "ok"), lo=(74, "warn"), vt="74%", vl="warn")]
        self.assertEqual(sep_color(warn_cells), "yellow")     # 有快用完的：黃
        self.assertEqual(sep_color(CELLS9), "red")            # 有用光的：紅


if __name__ == "__main__":
    unittest.main()
