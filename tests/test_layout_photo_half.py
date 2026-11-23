"""weave.layout 的半照片版面（runtime/lua/layout_photo_half.lua）：photo_cards（左／上）、photo_list、photo_hero、photo_overlay（整頁照片＋小浮窗）。
每個版面在大螢幕、小螢幕、有／沒有 raster.text 時排出的場景都要通過 C 的 validate；另外驗：照片區大小、分界線、
顏色克制（只有黑白加一個強調色，而且只在資料有 warn／bad 時才出現）、字高不低於 20 px、元素不夠時丟項目不丟合法性、小螢幕退回 photo_full。
raster.text 用 Lua 端的假 render 代替（CJK 一字一個字高寬、ASCII 0.6 倍），不依賴系統字型。"""
import unittest

import contract
from scene.binding import lib as scene_lib
from tests.test_layout_panels import BIG, C6, EMISSIVE_WIDE, EPAPER, MONO
from tests.test_runtime import RuntimeCase, cap

FAKE_RENDER = r'''
local MIN_PX = 1e9
local function fake_render(str, px, maxw)
  MIN_PX = math.min(MIN_PX, px)
  local w = 6
  for i = 1, #str do
    local b = str:byte(i)
    if b < 128 then w = w + math.floor(0.6 * px) elseif b >= 192 then w = w + px end
  end
  local h = math.floor(px * 1.45)
  local stride = (w + 7) // 8
  local rows = {}
  for y = 0, h - 1 do
    local bytes = {}
    local ink_row = y >= math.floor(px * 0.3) and y < math.floor(px * 1.1)
    for bx = 0, stride - 1 do
      local b = 0
      if ink_row then
        for k = 0, 7 do
          local x = bx * 8 + k
          if x >= 3 and x < w - 3 then b = b | (0x80 >> k) end
        end
      end
      bytes[#bytes + 1] = string.char(b)
    end
    rows[#rows + 1] = table.concat(bytes)
  end
  return { ok = true, w = w, h = h, bits = table.concat(rows) }
end
'''

CASES = r'''
local L = weave.layout
local ALERT = ALERT ~= false
local function image_for(spec, kind)
  if not spec.max_image_bytes or not IMAGE then return nil end
  local a = L.photo_half_area(spec, kind)
  return { w = a.w, h = a.h, bpp = 4, bits = string.rep("\0", ((a.w * 4 + 7) // 8) * a.h) }
end
local function lvl(l) return ALERT and l or "ok" end
local CARDS = {
  { title = "室溫", value = "26.4", unit = "°C", level = "ok", word = "舒適" },
  { title = "濕度", value = "78", unit = "%", level = lvl("warn"), word = "偏高" },
  { title = "燈", value = "2", unit = "盞亮著", level = "ok", word = "共 3 盞" },
  { title = "天氣", value = "22", unit = "°C", level = "ok", word = "多雲" },
}
local CASES = {
  photo_cards_left = function(spec, o) o.image, o.cards, o.edge = image_for(spec, "cards_left"), CARDS, "left" return L.photo_cards(spec, o) end,
  photo_cards_top = function(spec, o) o.image, o.cards, o.edge = image_for(spec, "cards_top"), CARDS, "top" return L.photo_cards(spec, o) end,
  photo_list = function(spec, o)
    o.image, o.date, o.weekday = image_for(spec, "list"), "11月23日", "星期一"
    o.rows = {
      { label = "天氣", value = "22", unit = "°C", word = "多雲" },
      { label = "室內　溫度／濕度", value = "26.4", unit = "°C", value2 = "78", unit2 = "%", level2 = lvl("warn") },
      { label = "燈", value = "2", unit = "盞亮著", word = "共 3 盞" },
      { label = "電量", value = "86", unit = "%" },
    }
    return L.photo_list(spec, o)
  end,
  photo_hero = function(spec, o)
    o.image, o.title = image_for(spec, "hero"), "host 現況"
    o.hero = { title = "今天待辦", value = "3", unit = "件", level = lvl("warn"), lines = { "完成 2 件　延後 0 件" } }
    o.rows = { { label = "進行中", state = "2 件", level = "ok" }, { label = "主機溫度", state = "58°C", level = "ok" },
               { label = "主機負載", state = "23%", level = "ok" }, { label = "Hub 上線", state = "3 天 4 小時", level = "ok" } }
    return L.photo_hero(spec, o)
  end,
}
local function overlay(corner)
  return function(spec, o)
    o.image, o.corner = image_for(spec, "full"), corner
    o.date, o.weekday, o.cond, o.high, o.low, o.rain = "11月23日", "星期一", "雨", "20°", "16°", "降雨 4 mm"
    if ALERT then o.alert = "電量 15%" end
    return L.photo_overlay(spec, o)
  end
end
CASES.photo_overlay_br, CASES.photo_overlay_tl, CASES.photo_overlay_bottom = overlay("br"), overlay("tl"), overlay("bottom")
local ORDER = { "photo_cards_left", "photo_cards_top", "photo_list", "photo_hero", "photo_overlay_br", "photo_overlay_tl", "photo_overlay_bottom" }
'''


def board_hw(w, h, **kw):
    return dict(BIG, width=w, height=h, **kw)


class HalfCase(RuntimeCase):
    def run_half(self, specs, render=True, image=True, alert=True):
        """對每個螢幕、每個版面各排一次場景並 show；回傳 {(螢幕索引, 版面): (scene, info, 最小請求字高)}。"""
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(i + 1, "display.scene", methods={"show": ["scene"]}, spec=sp) for i, sp in enumerate(specs)]}}
        script = '''local weave = require "weave"
          local IMAGE = %s
          local ALERT = %s
          %s
          %s
          local RENDER = %s
          for _, s in ipairs(weave.need("s")) do
            for _, name in ipairs(ORDER) do
              MIN_PX = 1e9
              local scene, info = CASES[name](s.spec, { render = RENDER })
              weave.log(name .. "|" .. tostring(info.shown) .. "|" .. tostring(info.degraded) .. "|" .. tostring(info.photo) .. "|" .. tostring(MIN_PX))
              s:show(scene)
            end
          end''' % ("true" if image else "false", "true" if alert else "false", FAKE_RENDER, CASES, "fake_render" if render else "nil")
        r = self.rt(script, init={"needs": needs})
        out, last = {}, None
        for _ in range(len(specs) * 7):
            while True:
                m = r.recv(5)
                if m["op"] == "log":
                    last = m["msg"].decode()
                elif m["op"] == "call":
                    break
            r.send({"op": "reply", "id": m["id"], "ok": True, "result": {"ok": True}})
            name, shown, degraded, photo, minpx = last.split("|")
            out[(m["handle"] - 1, name)] = (contract.checker(lenient=True).check("Scene", m["args"]["scene"]),
                                            {"shown": int(shown), "degraded": degraded, "photo": photo}, float(minpx))
        return out

    def valid(self, spec, scene, what=""):
        res = scene_lib().validate(spec, scene)
        self.assertTrue(res.ok, "%s %dx%d：%s" % (what, spec["width"], spec["height"], res.message))
        self.assertTrue({e.get("color") for e in scene["elements"] if e.get("color")} <= set(spec["palette"]), what)


class Valid(HalfCase):
    SPECS = [BIG, EPAPER, C6, MONO, EMISSIVE_WIDE]

    def test_valid_on_every_screen_with_and_without_raster_text(self):
        for render in (True, False):
            got = self.run_half(self.SPECS, render=render)
            self.assertEqual(len(got), len(self.SPECS) * 7)
            for (i, name), (scene, _, _) in got.items():
                self.valid(self.SPECS[i], scene, "%s render=%s" % (name, render))

    def test_big_screen_shows_everything_from_the_samples(self):
        got = self.run_half([BIG])
        shown = {name: info["shown"] for (_, name), (_, info, _) in got.items()}
        self.assertEqual(shown, {"photo_cards_left": 4, "photo_cards_top": 4, "photo_list": 4, "photo_hero": 4,
                                 "photo_overlay_br": 1, "photo_overlay_tl": 1, "photo_overlay_bottom": 1})

    def test_small_screens_fall_back_to_a_full_frame_photo(self):
        got = self.run_half([EPAPER, C6, MONO])
        for (i, name), (scene, info, _) in got.items():
            self.assertEqual(info["degraded"], "photo_full", (i, name))
            self.assertGreater(info["shown"], 0)

    def test_element_budget_drops_items_not_validity(self):
        tight = dict(BIG, max_elements=14)
        got = self.run_half([tight, BIG])
        for name in ("photo_cards_left", "photo_cards_top", "photo_list", "photo_hero", "photo_overlay_br"):
            self.valid(tight, got[(0, name)][0], name)
            self.assertLessEqual(got[(0, name)][1]["shown"], got[(1, name)][1]["shown"], name)
        self.assertLess(got[(0, "photo_cards_left")][1]["shown"], 4)


class Geometry(HalfCase):
    def test_photo_areas_follow_the_agreed_split(self):
        extra = '''
          for _, s in ipairs(weave.need("s")) do
            for _, kind in ipairs({ "cards_left", "list", "hero", "cards_top" }) do
              local a = weave.layout.photo_half_area(s.spec, kind)
              weave.log(string.format("AREA|%d|%d", a.w, a.h))
            end
          end'''
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(i + 1, "display.scene", methods={"show": ["scene"]}, spec=sp) for i, sp in enumerate([BIG, EPAPER])]}}
        r = self.rt('local weave = require "weave"\n' + extra, init={"needs": needs})
        self.assertEqual(r.logs(8), ["AREA|400|480", "AREA|480|480", "AREA|400|480", "AREA|800|259"] + ["AREA|200|200"] * 4)

    def test_photo_is_the_exact_area_and_a_black_rule_separates_it_from_the_info(self):
        got = self.run_half([BIG])
        want = {"photo_cards_left": (400, 480, "x"), "photo_hero": (400, 480, "x"), "photo_list": (480, 480, "x"),
                "photo_cards_top": (800, 259, "y")}
        for name, (w, h, axis) in want.items():
            scene = got[(0, name)][0]
            img = [e for e in scene["elements"] if e["kind"] == "image"]
            self.assertEqual(len(img), 1, name)
            self.assertEqual((img[0]["x"], img[0]["y"], img[0]["w"], img[0]["h"]), (0, 0, w, h), name)
            rule = [e for e in scene["elements"] if e["kind"] == "rect" and e["color"] == "black" and e.get("filled")
                    and (e["x"] == w if axis == "x" else e["y"] == h)]
            self.assertTrue(rule and rule[0]["w" if axis == "y" else "h"] >= (800 if axis == "y" else 480), name)
            self.assertGreaterEqual(rule[0]["h" if axis == "y" else "w"], 3, name)
            # 資訊區的東西都在分界線之外
            for e in scene["elements"]:
                if e["kind"] in ("mask", "text") or (e["kind"] == "rect" and e is not rule[0]):
                    if axis == "x":
                        self.assertGreaterEqual(e["x"], w + rule[0]["w"], (name, e["kind"]))
                    else:
                        self.assertGreaterEqual(e["y"], h + rule[0]["h"], (name, e["kind"]))

    def test_without_a_photo_a_placeholder_is_drawn_in_the_same_place(self):
        got = self.run_half([BIG], image=False)
        for (_, name), (scene, info, _) in got.items():
            self.assertEqual(info["photo"], "placeholder", name)
            self.assertNotIn("image", [e["kind"] for e in scene["elements"]])


class Overlay(HalfCase):
    BOXES = {"photo_overlay_br": (554, 344, 230, 120), "photo_overlay_tl": (16, 16, 260, 140), "photo_overlay_bottom": (0, 424, 800, 56)}

    def test_box_is_an_exact_solid_rectangle_over_a_full_page_photo(self):
        got = self.run_half([BIG])
        for name, (x, y, w, h) in self.BOXES.items():
            scene = got[(0, name)][0]
            els = scene["elements"]
            self.assertEqual(els[0]["kind"], "image", name)
            self.assertEqual((els[0]["x"], els[0]["y"], els[0]["w"], els[0]["h"]), (0, 0, 800, 480), name)
            outer, inner = els[1], els[2]
            self.assertEqual((outer["x"], outer["y"], outer["w"], outer["h"], outer["color"], outer["filled"]), (x, y, w, h, "black", True), name)
            self.assertEqual((inner["color"], inner["filled"]), ("white", True), name)       # 白底實心，照片的點透不進來
            for e in els[1:]:       # 浮窗之外沒有任何東西（只動這一塊就能局部刷新）
                self.assertGreaterEqual(e["x"], x, name)
                self.assertGreaterEqual(e["y"], y, name)
                self.assertLessEqual(e["x"] + e["w"], x + w, (name, e))
                self.assertLessEqual(e["y"] + e["h"], y + h, (name, e))

    def test_info_reports_the_same_box(self):
        extra = '''
          for _, s in ipairs(weave.need("s")) do
            for _, c in ipairs({ "br", "tl", "bottom" }) do
              local _, info = weave.layout.photo_overlay(s.spec, { corner = c, date = "00" })
              weave.log(string.format("BOX|%d|%d|%d|%d", info.box.x, info.box.y, info.box.w, info.box.h))
            end
          end'''
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(1, "display.scene", methods={"show": ["scene"]}, spec=BIG)]}}
        r = self.rt('local weave = require "weave"\n' + extra, init={"needs": needs})
        self.assertEqual(r.logs(3), ["BOX|%d|%d|%d|%d" % b for b in self.BOXES.values()])

    def test_nothing_that_goes_stale_is_drawn(self):
        # 慢刷原則：版面函式不認得時鐘、現在的溫度、燈；呼叫端沒給的欄位就不會有任何文字
        got = self.run_half([BIG], alert=False)
        scene = got[(0, "photo_overlay_br")][0]
        self.assertEqual(sum(1 for e in scene["elements"] if e["kind"] == "mask" and e["color"] == "red"), 0)


class Restraint(HalfCase):
    def test_only_black_white_and_one_accent_and_the_accent_only_for_alerts(self):
        calm = self.run_half([BIG], alert=False)
        alert = self.run_half([BIG], alert=True)
        for name in ("photo_cards_left", "photo_cards_top", "photo_list", "photo_hero", "photo_overlay_br", "photo_overlay_tl", "photo_overlay_bottom"):
            colors = lambda got: {e["color"] for e in got[(0, name)][0]["elements"] if e.get("color")}   # noqa: E731
            self.assertEqual(colors(calm) - {"black", "white"}, set(), name)             # 沒有異常：完全黑白
            self.assertEqual(colors(alert) - {"black", "white"}, {"red"}, name)          # 有異常：只多一個紅

    def test_text_is_never_requested_below_20px_on_the_big_screen(self):
        got = self.run_half([BIG])
        for (_, name), (_, _, minpx) in got.items():
            self.assertGreaterEqual(minpx, 20, name)


class Capacity(HalfCase):
    def test_capacity_functions_agree_with_what_is_drawn(self):
        extra = '''
          for _, s in ipairs(weave.need("s")) do
            local sp = s.spec
            weave.log(string.format("CAP|%d|%d|%d|%d", L.photo_cards_capacity(sp, { render = RENDER }),
              L.photo_cards_capacity(sp, { render = RENDER, edge = "top" }), L.photo_list_capacity(sp, { render = RENDER }),
              L.photo_hero_capacity(sp, { render = RENDER })))
          end'''
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(i + 1, "display.scene", methods={"show": ["scene"]}, spec=sp) for i, sp in enumerate([BIG, EPAPER])]}}
        r = self.rt('local weave = require "weave"\n%s\n%s\nlocal RENDER = fake_render\n%s' % (FAKE_RENDER, CASES, extra), init={"needs": needs})
        big, epaper = [[int(x) for x in line.split("|")[1:]] for line in r.logs(2)]
        self.assertEqual(big, [4, 4, 5, 7])      # 卡片：元素上限 40、每張最壞 7 個（外框 2＋標題＋數字＋單位＋色塊 2）所以 4 張；清單 5 列；狀態列 7 列（縮字級到下限 20 px 為止）
        self.assertEqual(epaper, [2, 2, 2, 2])   # 小螢幕退回 photo_full：資訊列放前兩個值


if __name__ == "__main__":
    unittest.main()
