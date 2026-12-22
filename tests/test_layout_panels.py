"""weave.layout 的整頁版面（runtime/lua/layout_panels.lua）：photo_full、photo_sidebar、card_grid、hero_list、bar_panel、today。
每個版面在大螢幕（800×480 六色）、小螢幕（200×200 四色、240×284 發光 LCD、128×64 單色）、有／沒有 raster.text 時，
排出的場景都要通過 C 的 validate；容量、退化、元素上限、照片與佔位、遮罩裁切各有一個測試。
遮罩用 Lua 端的假 render（實心塊，上下左右各留白）代替 raster.text，不依賴系統字型。"""
import unittest

import contract
from scene.binding import lib as scene_lib
from plugins.library import load_board
from tests.test_runtime import RuntimeCase, cap


def board_spec(board_id):
    return dict(load_board(board_id)["capability"][0]["spec"])


BIG = board_spec("sim-spectra6-800x480")
EPAPER = board_spec("waveshare-esp32-s3-epaper-1.54g")
C6 = board_spec("waveshare-esp32-c6-touch-lcd-1.83")
MONO = board_spec("sim-mono-128x64")
EMISSIVE_WIDE = board_spec("waveshare-esp32-s3-touch-lcd-3.49")

# 假的 raster.text：每個字寬 0.8 倍字級（ASCII 0.5 倍）、高 1.45 倍字級；墨跡是中間一塊實心，四周留白（要靠版面裁掉）。
FAKE_RENDER = r'''
local function fake_render(str, px, maxw)
  local chars, ascii = 0, 0
  for i = 1, #str do
    local b = str:byte(i)
    if b < 128 then ascii = ascii + 1 elseif b >= 192 then chars = chars + 1 end
  end
  local w = math.floor(chars * px * 0.8 + ascii * px * 0.5) + 6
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
local function image_for(spec, kind)
  if not spec.max_image_bytes or not IMAGE then return nil end
  local a = L.photo_area(spec, kind)
  local bits = string.rep("\0", ((a.w * 4 + 7) // 8) * a.h)
  return { w = a.w, h = a.h, bpp = 4, bits = bits }
end
local CASES = {
  photo_full = function(spec, o)
    o.image, o.info = image_for(spec, "full"), { "14:00", "26.4°C" }
    return L.photo_full(spec, o)
  end,
  photo_sidebar = function(spec, o)
    o.image = image_for(spec, "sidebar")
    o.date, o.weekday, o.time, o.weather, o.temp = "11月23日", "星期一", "14:00", "多雲　降雨 30%", "22°C"
    o.lines = { "室內　26.4°C", "濕度　58%" }
    return L.photo_sidebar(spec, o)
  end,
  card_grid = function(spec, o)
    o.cards = {
      { title = "室溫", value = "26.4", unit = "°C", level = "ok" }, { title = "濕度", value = "78", unit = "%", level = "warn", word = "偏高" },
      { title = "空氣品質", value = "12", unit = "μg/m³", level = "ok" }, { title = "燈", value = "3", unit = "盞亮著", level = "ok" },
      { title = "電量", value = "18", unit = "%", level = "bad", word = "偏低" }, { title = "主機負載", value = "41", unit = "%", level = "ok" },
    }
    return L.card_grid(spec, o)
  end,
  hero_list = function(spec, o)
    o.hero = { title = "客廳室溫", value = "26.4", unit = "°C", level = "ok", word = "舒適", lines = { "濕度　58%", "體感　27°C" } }
    o.title = "家裡現況"
    o.rows = {
      { label = "客廳燈", state = "開著", level = "ok" }, { label = "冷氣", state = "26°C 運轉", level = "ok" },
      { label = "空氣清淨機", state = "自動", level = "ok" }, { label = "洗衣機", state = "關閉" },
      { label = "排程進度", state = "7／12", level = "warn" }, { label = "大門", state = "未上鎖", level = "bad" },
    }
    return L.hero_list(spec, o)
  end,
  bar_panel = function(spec, o)
    o.title, o.right = "AI 額度", "更新 14:00"
    o.rows = {
      { label = "Claude 5 小時", value = 94, value_text = "94%", detail = "還有 4 小時 20 分", level = "ok" },
      { label = "Claude 本週", value = 58, value_text = "58%", detail = "週四重置", level = "ok" },
      { label = "Codex 本週", value = 23, value_text = "23%", detail = "週五重置", level = "warn" },
      { label = "Gemini 今日", value = 8, value_text = "8%", detail = "1 小時後重置", level = "bad" },
      { label = "Kimi 本月", value = 71, value_text = "71%", detail = "12 月 1 日重置", level = "ok" },
    }
    return L.bar_panel(spec, o)
  end,
  today = function(spec, o)
    o.date, o.weekday, o.reminder = "11月23日", "星期一", "提醒：今晚倒垃圾（資源回收日）"
    o.items = { { time = "09:30", text = "牙醫回診", next = true }, { time = "12:00", text = "和媽媽吃午餐" },
                { time = "15:00", text = "週會（線上）" }, { time = "19:30", text = "接小孩下課" } }
    return L.today(spec, o)
  end,
}
local ORDER = { "photo_full", "photo_sidebar", "card_grid", "hero_list", "bar_panel", "today" }
'''


class PanelCase(RuntimeCase):
    def run_panels(self, specs, render=True, image=False, extra=""):
        """對每個螢幕、每個版面各排一次場景並 show；回傳 {(螢幕索引, 版面): (scene, info 字串)}。"""
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(i + 1, "display.scene", methods={"show": ["scene"]}, spec=sp) for i, sp in enumerate(specs)]}}
        script = '''local weave = require "weave"
          local IMAGE = %s
          %s
          %s
          local RENDER = %s
          %s
          for _, s in ipairs(weave.need("s")) do
            for _, name in ipairs(ORDER) do
              local scene, info = CASES[name](s.spec, { render = RENDER })
              weave.log(name .. "|" .. tostring(info.shown) .. "|" .. tostring(info.degraded) .. "|" .. tostring(info.photo))
              s:show(scene)
            end
          end''' % ("true" if image else "false", FAKE_RENDER, CASES, "fake_render" if render else "nil", extra)
        r = self.rt(script, init={"needs": needs})
        out, last = {}, None
        for _ in range(len(specs) * 6):
            while True:
                m = r.recv(5)
                if m["op"] == "log":
                    last = m["msg"].decode()
                elif m["op"] == "call":
                    break
            r.send({"op": "reply", "id": m["id"], "ok": True, "result": {"ok": True}})
            name, shown, degraded, photo = last.split("|")
            out[(m["handle"] - 1, name)] = (contract.checker(lenient=True).check("Scene", m["args"]["scene"]),
                                            {"shown": int(shown), "degraded": degraded, "photo": photo})
        return out

    def valid(self, spec, scene, what=""):
        res = scene_lib().validate(spec, scene)
        self.assertTrue(res.ok, "%s %dx%d：%s" % (what, spec["width"], spec["height"], res.message))
        self.assertTrue({e.get("color") for e in scene["elements"] if e.get("color")} <= set(spec["palette"]), what)


class AllLayoutsAreValid(PanelCase):
    SPECS = [BIG, EPAPER, C6, MONO, EMISSIVE_WIDE]

    def test_valid_on_every_screen_with_and_without_raster_text(self):
        for render in (True, False):
            got = self.run_panels(self.SPECS, render=render, image=True)
            self.assertEqual(len(got), len(self.SPECS) * 6)
            for (i, name), (scene, info) in got.items():
                self.valid(self.SPECS[i], scene, "%s render=%s" % (name, render))

    def test_big_screen_shows_everything_from_the_samples(self):
        got = self.run_panels([BIG])
        shown = {name: info["shown"] for (_, name), (_, info) in got.items()}
        self.assertEqual(shown, {"photo_full": 2, "photo_sidebar": 7, "card_grid": 6, "hero_list": 6, "bar_panel": 5, "today": 4})

    def test_no_raster_text_still_draws_ascii_only(self):
        got = self.run_panels([BIG], render=False)
        for (_, name), (scene, info) in got.items():
            for e in scene["elements"]:
                if e["kind"] == "text":
                    self.assertTrue(all(32 <= ord(c) < 127 for c in e["text"]), (name, e["text"]))
        scene = got[(0, "card_grid")][0]
        self.assertIn("26.4", [e["text"] for e in scene["elements"] if e["kind"] == "text"])

    def test_emissive_screen_uses_a_dark_theme_light_screen_a_white_one(self):
        got = self.run_panels([BIG, C6])
        self.assertEqual(got[(0, "card_grid")][0]["background"], "white")
        self.assertEqual(got[(1, "card_grid")][0]["background"], "black")


class Photos(PanelCase):
    def test_image_element_is_used_when_given_and_placeholder_otherwise(self):
        with_img = self.run_panels([BIG], image=True)
        for name in ("photo_full", "photo_sidebar"):
            scene, info = with_img[(0, name)]
            self.assertEqual(info["photo"], "image", name)
            self.assertEqual([e["kind"] for e in scene["elements"]].count("image"), 1)
            self.assertNotIn("polyline", [e["kind"] for e in scene["elements"]])
        img = [e for e in with_img[(0, "photo_sidebar")][0]["elements"] if e["kind"] == "image"][0]
        self.assertEqual((img["x"], img["y"], img["w"], img["h"]), (0, 0, 528, 480))      # 約 2/3 寬
        full = [e for e in with_img[(0, "photo_full")][0]["elements"] if e["kind"] == "image"][0]
        self.assertEqual((full["w"], full["h"]), (800, 480))
        without = self.run_panels([BIG], image=False)
        for name in ("photo_full", "photo_sidebar"):
            scene, info = without[(0, name)]
            self.assertEqual(info["photo"], "placeholder")
            self.assertNotIn("image", [e["kind"] for e in scene["elements"]])
            self.assertIn("polyline", [e["kind"] for e in scene["elements"]])

    def test_screen_without_image_support_gets_the_placeholder(self):
        got = self.run_panels([EPAPER, C6], image=True)       # 這兩塊沒有 max_image_bytes
        for key, (scene, info) in got.items():
            if key[1].startswith("photo"):
                self.assertEqual(info["photo"], "placeholder", key)

    def test_bad_image_falls_back_to_placeholder_instead_of_rejecting_the_scene(self):
        script = '''local weave = require "weave"
          local s = weave.need("s")[1]
          local bad = { w = 800, h = 480, bpp = 4, bits = "short" }
          local big = { w = 801, h = 480, bpp = 4, bits = string.rep("\\0", 400 * 480) }
          local bpp3 = { w = 800, h = 480, bpp = 3, bits = string.rep("\\0", 300 * 480) }
          for _, img in ipairs({ bad, big, bpp3 }) do
            local scene, info = weave.layout.photo_full(s.spec, { image = img })
            weave.log(tostring(info.photo))
            s:show(scene)
          end'''
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(1, "display.scene", methods={"show": ["scene"]}, spec=BIG)]}}
        r = self.rt(script, init={"needs": needs})
        for _ in range(3):
            m = r.recv_until("call")
            r.send({"op": "reply", "id": m["id"], "ok": True, "result": {"ok": True}})
            scene = contract.checker(lenient=True).check("Scene", m["args"]["scene"])
            self.valid(BIG, scene, "bad image")
            self.assertNotIn("image", [e["kind"] for e in scene["elements"]])

    def test_photo_area_is_two_thirds_for_sidebar_and_full_when_too_narrow(self):
        extra = '''
          for _, s in ipairs(weave.need("s")) do
            local a, b = weave.layout.photo_area(s.spec, "sidebar"), weave.layout.photo_area(s.spec, "full")
            weave.log(string.format("AREA|%d|%d|%d|%d", a.w, a.h, b.w, b.h))
          end'''
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(i + 1, "display.scene", methods={"show": ["scene"]}, spec=sp) for i, sp in enumerate([BIG, EPAPER])]}}
        r = self.rt('local weave = require "weave"\n' + extra, init={"needs": needs})
        self.assertEqual(r.logs(2), ["AREA|528|480|800|480", "AREA|200|200|200|200"])


class Degrade(PanelCase):
    def test_sidebar_falls_back_to_full_frame_on_narrow_screens(self):
        got = self.run_panels([BIG, EPAPER, C6, MONO])
        self.assertEqual(got[(0, "photo_sidebar")][1]["degraded"], "nil")
        for i in (1, 2, 3):
            scene, info = got[(i, "photo_sidebar")]
            self.assertEqual(info["degraded"], "photo_full", i)
            self.assertGreater(info["shown"], 0)

    def test_small_screens_show_fewer_items_but_never_overflow(self):
        got = self.run_panels([BIG, EPAPER])
        self.assertLess(got[(1, "hero_list")][1]["shown"], got[(0, "hero_list")][1]["shown"])
        for name in ("card_grid", "hero_list", "bar_panel", "today"):
            self.assertGreaterEqual(got[(1, name)][1]["shown"], 1, name)

    def test_capacity_functions_agree_with_what_is_drawn(self):
        extra = '''
          for _, s in ipairs(weave.need("s")) do
            local spec = s.spec
            weave.log(string.format("CAP|%d|%d|%d|%d|%d|%d", L.photo_full_capacity(spec, { render = RENDER }),
              L.photo_sidebar_capacity(spec, { render = RENDER }), L.card_grid_capacity(spec, { render = RENDER }),
              L.hero_list_capacity(spec, { render = RENDER }), L.bar_panel_capacity(spec, { render = RENDER }),
              L.today_capacity(spec, { render = RENDER })))
          end'''
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(i + 1, "display.scene", methods={"show": ["scene"]}, spec=sp) for i, sp in enumerate([BIG, EPAPER, MONO])]}}
        r = self.rt('local weave = require "weave"\n%s\n%s\nlocal RENDER = fake_render\n%s' % (FAKE_RENDER, CASES, extra),
                    init={"needs": needs})
        caps = [[int(x) for x in line.split("|")[1:]] for line in r.logs(3)]
        big, epaper, mono = caps
        self.assertEqual(big, [3, 7, 6, 7, 6, 4])             # 元素上限 40：卡片格 6 張（細框）、清單 7 列、橫條 6 列、行程 4 條（有提醒時）
        self.assertEqual(epaper[1], 0)                         # 側欄放不下
        for c in epaper + mono:
            self.assertGreaterEqual(c, 0)
        self.assertLess(epaper[2], big[2] + 1)


class ElementBudget(PanelCase):
    def test_card_grid_drops_cards_not_validity_when_elements_run_out(self):
        tight = dict(BIG, max_elements=20)
        roomy = dict(BIG, max_elements=100)
        got = self.run_panels([tight, BIG, roomy])
        shown = [got[(i, "card_grid")][1]["shown"] for i in range(3)]
        self.assertLess(shown[0], 6)
        self.assertEqual(shown[1:], [6, 6])
        thick = lambda scene: sum(1 for e in scene["elements"] if e["kind"] == "rect" and e.get("filled") and e.get("radius") and e["color"] == "black")  # noqa: E731
        self.assertEqual(thick(got[(1, "card_grid")][0]), 0)   # 40 個元素放 6 張只夠細框
        self.assertEqual(thick(got[(2, "card_grid")][0]), 6)   # 100 個元素用粗框
        for i, spec in enumerate([tight, BIG, roomy]):
            for name in ("hero_list", "bar_panel", "today", "photo_sidebar"):
                self.valid(spec, got[(i, name)][0], name)


class Crop(PanelCase):
    def test_masks_are_cropped_to_their_ink(self):
        got = self.run_panels([BIG])
        count = 0
        for (_, name), (scene, info) in got.items():
            for e in scene["elements"]:
                if e["kind"] == "mask" and e["w"] > 24:           # 文字遮罩（圓點另算）
                    stride = (e["w"] + 7) // 8
                    bits = e["bits"]
                    self.assertTrue(any(bits[:stride]), (name, "第一列是空的"))
                    self.assertTrue(any(bits[-stride:]), (name, "最後一列是空的"))
                    count += 1
        self.assertGreater(count, 20)

    def test_big_text_can_sit_at_the_top_edge(self):
        got = self.run_panels([BIG])
        scene = got[(0, "today")][0]
        date = max((e for e in scene["elements"] if e["kind"] == "mask"), key=lambda e: e["h"])
        self.assertLessEqual(date["y"], 40)                      # 沒裁的話假 render 的字頂要在 0.3 倍字級（約 30 px）之後
        self.assertGreaterEqual(date["y"], 0)

    def test_status_dots_are_small_masks(self):
        got = self.run_panels([BIG])
        scene = got[(0, "hero_list")][0]
        dots = [e for e in scene["elements"] if e["kind"] == "mask" and e["w"] == e["h"] and e["w"] < 40]
        self.assertEqual(len(dots), 6)
        self.assertEqual({e["color"] for e in dots}, {"green", "black", "yellow", "red"})   # 關閉是空心的黑圈


if __name__ == "__main__":
    unittest.main()
