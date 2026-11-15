"""weave-rt 的虛擬時鐘、weave.now／settings，以及 weave.layout 的橫條清單與訊息頁。"""
import itertools
import unittest

import contract
from scene.binding import lib as scene_lib
from tests.test_runtime import SPEC_E, RuntimeCase, cap

C6_SPEC = dict(SPEC_E, width=240, height=284, palette=["white", "black", "red", "yellow", "green", "blue", "gray"],
               max_mask_bytes=8520, refresh="fast")
MONO_SPEC = dict(SPEC_E, width=128, height=64, palette=["white", "black"], max_elements=20, max_mask_bytes=1024,
                 refresh="fast")


class VirtualClockTests(RuntimeCase):
    def vrt(self, lua, **kw):
        return self.rt(lua, args=["--virtual-clock"], **kw)

    def test_every_fires_once_per_period_with_exact_times(self):
        r = self.vrt('''local weave = require "weave"
          weave.every(900, function() weave.log("every", weave.now()) end)
          weave.sleep(1800)
          weave.log("main", weave.now())''')
        r.send({"op": "advance", "seconds": 899})
        with self.assertRaises(TimeoutError):
            r.recv_until("log", timeout=0.4)
        r.send({"op": "advance", "seconds": 3601})
        got = r.logs(6)
        self.assertEqual(got[0], "every 900.0")
        self.assertEqual(sorted(got[1:3]), ["every 1800.0", "main 1800.0"])      # 同一刻到期的兩個，順序不保證
        self.assertEqual(got[3:], ["every 2700.0", "every 3600.0", "every 4500.0"])

    def test_advance_is_refused_without_virtual_clock(self):
        r = self.rt('local weave = require "weave"\nweave.sleep(60)')
        r.send({"op": "advance", "seconds": 100})
        m = r.recv_until("error")
        self.assertIn("virtual-clock", m["msg"].decode())

    def test_settings_reach_the_app(self):
        r = self.rt('''local weave = require "weave"
          weave.log(weave.settings.interval_minutes, weave.settings.max_rows)''',
                    init={"settings": {"interval_minutes": 15, "max_rows": 5}})
        self.assertEqual(r.logs(1), ["15 5"])


def lua_lit(v):
    if isinstance(v, dict):
        return "{" + ",".join("%s=%s" % (k, lua_lit(x)) for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "{" + ",".join(lua_lit(x) for x in v) + "}"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return '"%s"' % v
    return repr(v)


ROWS = [
    {"label": "CLAUDE 5H", "value": 35.0, "value_text": "35%", "detail": "2h10m", "level": "ok"},
    {"label": "CLAUDE WK", "value": 74.0, "value_text": "74%", "detail": "3d", "level": "warn"},
    {"label": "WORK 5H", "value": 12.0, "value_text": "12%", "detail": "4h20m", "level": "ok"},
    {"label": "WORK WK", "value": 93.0, "value_text": "93%", "detail": "1d", "level": "bad"},
    {"label": "CODEX MO", "value": None, "value_text": "?", "detail": "3h ago", "level": "unknown"},
]


class BarListTests(RuntimeCase):
    def run_layout(self, specs, calls):
        """對每個 spec 呼叫 Lua 的版面函式。calls：Lua 運算式，可用 s（螢幕）；回傳 [(spec, scene, extra)]。"""
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(i + 1, "display.scene", methods={"show": ["scene"]}, spec=sp) for i, sp in enumerate(specs)]}}
        script = '''local weave = require "weave"
          for _, s in ipairs(weave.need("s")) do
            local scene = %s
            s:show(scene)
          end''' % calls
        r = self.rt(script, init={"needs": needs})
        out = []
        for _ in specs:
            m = r.recv_until("call")
            r.send({"op": "reply", "id": m["id"], "ok": True, "result": {"ok": True}})
            out.append((specs[m["handle"] - 1], contract.checker(lenient=True).check("Scene", m["args"]["scene"])))
        return out

    def check(self, spec, raw):
        scene = contract.checker(lenient=True).check("Scene", raw)
        return scene_lib().validate(spec, scene), scene

    def rows_lua(self, rows):
        parts = []
        for r in rows:
            d = {k: v for k, v in r.items() if v is not None}
            parts.append(lua_lit(d))
        return "{" + ",".join(parts) + "}"

    def test_valid_and_colors_follow_the_level_on_every_screen(self):
        specs = [SPEC_E, C6_SPEC, MONO_SPEC]
        got = self.run_layout(specs, "weave.layout.bar_list(s.spec, { title = 'AI', right = 'UPD 10:42', rows = %s })"
                              % self.rows_lua(ROWS[:4]))
        for spec, raw in got:
            res, scene = self.check(spec, raw)
            self.assertTrue(res.ok, (spec["width"], spec["height"], res.message))
            used = {e["color"] for e in scene["elements"]}
            self.assertTrue(used <= set(spec["palette"]))
        epaper = got[0][1]
        fills = [e["color"] for e in epaper["elements"] if e["kind"] == "rect" and e.get("filled") and e["h"] > 2]
        self.assertEqual(fills, ["black", "yellow", "black", "red"])          # 低於 70 黑、70–90 黃、90 以上紅
        pct = {e["text"]: e["color"] for e in epaper["elements"] if e["kind"] == "text" and e["text"].endswith("%")}
        self.assertEqual(pct["93%"], "red")
        self.assertEqual(pct["74%"], "black")                                # 黃色不拿來寫字
        c6 = got[1][1]
        fills = [e["color"] for e in c6["elements"] if e["kind"] == "rect" and e.get("filled") and e["h"] > 2]
        self.assertEqual(fills, ["green", "yellow", "green", "red"])         # 彩色螢幕：黑換成綠
        mono = got[2][1]
        self.assertEqual({e["color"] for e in mono["elements"]}, {"black"})

    def test_unknown_row_is_an_empty_box_with_a_question_mark(self):
        ((spec, raw),) = self.run_layout([SPEC_E], "weave.layout.bar_list(s.spec, { rows = %s })" % self.rows_lua(ROWS[4:]))
        res, scene = self.check(spec, raw)
        self.assertTrue(res.ok, res.message)
        self.assertIn("?", [e["text"] for e in scene["elements"] if e["kind"] == "text"])
        self.assertEqual([e for e in scene["elements"] if e["kind"] == "rect" and e.get("filled") and e["h"] > 2], [])

    def test_capacity_and_style_depend_on_the_screen(self):
        specs = [SPEC_E, C6_SPEC, MONO_SPEC]
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(i + 1, "display.scene", methods={"show": ["scene"]}, spec=sp) for i, sp in enumerate(specs)]}}
        r = self.rt('''local weave = require "weave"
          for _, s in ipairs(weave.need("s")) do
            weave.log(weave.layout.bar_list_capacity(s.spec))
          end''', init={"needs": needs})
        self.assertEqual([int(x) for x in r.logs(3)], [5, 7, 4])

    def test_too_many_rows_are_dropped_from_the_end_and_reported(self):
        many = [dict(ROWS[0], label="ROW %d" % i) for i in range(14)]
        ((spec, raw),) = self.run_layout([SPEC_E], "weave.layout.bar_list(s.spec, { rows = %s })" % self.rows_lua(many))
        res, scene = self.check(spec, raw)
        self.assertTrue(res.ok, res.message)
        labels = [e["text"] for e in scene["elements"] if e["kind"] == "text" and e["text"].startswith("ROW")]
        self.assertLess(len(labels), 14)
        self.assertEqual(labels, ["ROW %d" % i for i in range(len(labels))])

    def test_fewer_rows_use_the_taller_style(self):
        three = self.run_layout([SPEC_E], "weave.layout.bar_list(s.spec, { title = 'AI', rows = %s })" % self.rows_lua(ROWS[:3]))
        five = self.run_layout([SPEC_E], "weave.layout.bar_list(s.spec, { title = 'AI', rows = %s })" % self.rows_lua(ROWS[:5]))
        tiers3 = {e["tier"] for e in three[0][1]["elements"] if e["kind"] == "text" and e["text"].startswith(("CLAUDE", "WORK"))}
        tiers5 = {e["tier"] for e in five[0][1]["elements"] if e["kind"] == "text" and e["text"].startswith(("CLAUDE", "WORK"))}
        self.assertEqual(tiers3, {"medium"})
        self.assertEqual(tiers5, {"small"})

    def test_many_screen_shapes_always_validate(self):
        specs = [dict(SPEC_E, width=w, height=h, palette=pal, max_mask_bytes=(w + 7) // 8 * h)
                 for w, h, pal in itertools.product((128, 200, 240, 320), (64, 200, 284),
                                                    (["white", "black"], ["white", "black", "red", "yellow"],
                                                     ["white", "black", "red", "yellow", "green", "blue", "gray"]))]
        got = self.run_layout(specs, "weave.layout.bar_list(s.spec, { title = 'AI QUOTA', right = 'UPD 10:42', rows = %s })"
                              % self.rows_lua(ROWS))
        bad = []
        for spec, raw in got:
            res, _ = self.check(spec, raw)
            if not res.ok:
                bad.append((spec["width"], spec["height"], res.message))
        self.assertEqual(bad, [])

    def test_notice_page(self):
        specs = [SPEC_E, C6_SPEC, MONO_SPEC]
        got = self.run_layout(specs, "weave.layout.notice(s.spec, { title = 'AI QUOTA', right = 'UPD 10:42', "
                                     "headline = 'NO DATA', detail = 'NEVER OK', level = 'bad' })")
        for spec, raw in got:
            res, scene = self.check(spec, raw)
            self.assertTrue(res.ok, (spec["width"], spec["height"], res.message))
        e = got[0][1]
        head = [x for x in e["elements"] if x["kind"] == "text" and x["text"] == "NO DATA"][0]
        self.assertEqual(head["color"], "red")
        mono_head = [x for x in got[2][1]["elements"] if x["kind"] == "text" and x["text"] == "NO DATA"][0]
        self.assertEqual(mono_head["color"], "black")                        # 單色螢幕沒有紅色：退回前景色


if __name__ == "__main__":
    unittest.main()
