"""weave.layout.hit（點選判定）與 weave.layout.pager（翻頁，prev 長按跳第一頁）：Hub 與裝置共用的那一份 Lua（runtime/lua/layout.lua）。"""
import unittest

from tests.test_runtime import RuntimeCase


class HitTests(RuntimeCase):
    def run_lua(self, body):
        return self.rt('local weave = require "weave"\nlocal L = weave.layout\n' + body).logs

    def test_edges_include_bottom_right_pixel_and_exclude_the_next_one(self):
        out = self.run_lua('''
          local R = { { x = 10, y = 20, w = 100, h = 50, id = "a" } }
          local function id(x, y) local h = L.hit(R, x, y) return h and h.id or "none" end
          weave.log(id(10, 20), id(109, 69), id(110, 69), id(109, 70), id(9, 20), id(10, 19))''')(1)
        self.assertEqual(out, ["a a none none none none"])

    def test_overlap_takes_the_topmost(self):
        out = self.run_lua('''
          local R = { { x = 0, y = 0, w = 100, h = 100, id = "under" }, { x = 50, y = 50, w = 100, h = 100, id = "over" },
                      { x = 0, y = 0, w = 200, h = 200, id = "z-low", z = -1 } }
          local function id(x, y) return L.hit(R, x, y).id end
          weave.log(id(10, 10), id(60, 60), id(120, 120), id(120, 10))''')(1)
        self.assertEqual(out, ["under over over z-low"])

    def test_explicit_z_beats_list_order(self):
        out = self.run_lua('''
          local R = { { x = 0, y = 0, w = 10, h = 10, id = "first", z = 5 }, { x = 0, y = 0, w = 10, h = 10, id = "second" } }
          weave.log(L.hit(R, 3, 3).id, tostring(L.hit({}, 1, 1)), tostring(L.hit(nil, 1, 1)))''')(1)
        self.assertEqual(out, ["first nil nil"])


class PagerTests(RuntimeCase):
    def run_lua(self, body, n):
        return self.rt('local weave = require "weave"\nlocal L = weave.layout\n' + body).logs(n)

    def test_pages_and_range(self):
        out = self.run_lua('''
          local p = L.pager{ total = 7, per_page = 3 }
          local function r() local a, b = p:range() return p.page .. ":" .. a .. "-" .. b end
          local seen = { p:pages(), r() }
          p:key("next", "click") seen[#seen + 1] = r()
          p:key("next", "click") seen[#seen + 1] = r()
          weave.log(table.concat(seen, " "))
          local e = L.pager{ total = 0, per_page = 3 }
          local a, b = e:range()
          weave.log(e:pages(), a, b)''', 2)
        self.assertEqual(out, ["3 1:1-3 2:4-6 3:7-7", "1 1 0"])

    def test_prev_long_jumps_to_first_page(self):
        out = self.run_lua('''
          local p = L.pager{ total = 20, per_page = 3, page = 6 }
          local changed, edge = p:key("prev", "long")
          weave.log(tostring(changed), tostring(edge), p.page)
          changed, edge = p:key("prev", "long")
          weave.log(tostring(changed), tostring(edge), p.page)''', 2)
        self.assertEqual(out, ["true nil 1", "false nil 1"])

    def test_edges_are_reported_for_going_up_or_on(self):
        out = self.run_lua('''
          local p = L.pager{ total = 4, per_page = 3 }
          local _, e1 = p:key("prev", "click")
          local c2, e2 = p:key("next", "click")
          local c3, e3 = p:key("next", "click")
          local c4, e4 = p:key("prev", "click")
          weave.log(tostring(e1), tostring(c2), tostring(e2), tostring(c3), tostring(e3), tostring(c4), tostring(e4), p.page)''', 1)
        self.assertEqual(out, ["first true nil false last true nil 1"])

    def test_next_long_does_nothing_by_itself_and_page_is_clamped(self):
        out = self.run_lua('''
          local p = L.pager{ total = 4, per_page = 3 }
          local c, e = p:key("next", "long")
          weave.log(tostring(c), tostring(e), p.page)
          p:jump(99) weave.log(p.page)
          p:set_total(1) weave.log(p.page, p:pages())''', 3)
        self.assertEqual(out, ["false nil 1", "2", "1 1"])


if __name__ == "__main__":
    unittest.main()
