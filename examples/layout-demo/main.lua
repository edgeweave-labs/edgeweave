-- layout-demo: shows the full-screen layouts of weave.layout with fixed fake data. For design checks and verification only, not a real feature.
-- [settings] layout in app.toml picks the layout; size and palette are read from the screen's spec, so the same file runs on small and large screens.
-- The texts in the data are Traditional Chinese on purpose: they exercise the layouts with wide characters.
local weave = require "weave"
local screens = weave.need("screen")
local photos = weave.need("photos")
local render = weave.layout.renderer(weave.need("text"))
local which = weave.settings.layout or "card_grid"

local DATA = {}

-- Photo frame: photo.library converts the picture to the exact size; without a photo a placeholder is drawn
local function photo_for(spec, kind)
  if not photos or not spec.max_image_bytes then return nil end
  local a = (kind == "full" or kind == "sidebar") and weave.layout.photo_area(spec, kind) or weave.layout.photo_half_area(spec, kind)
  local r = photos:next(a.w, a.h, spec.palette, spec.panel_rgb, "cover", "photo")
  if not r.ok then weave.log("could not get the next photo:", tostring(r.error)) return nil end
  return { w = r.w, h = r.h, bpp = r.bpp, bits = r.bits }
end

DATA.photo_full = function(spec)
  return weave.layout.photo_full(spec, { render = render, image = photo_for(spec, "full"), info = { "14:00", "26.4°C" } })
end

DATA.photo_sidebar = function(spec)
  return weave.layout.photo_sidebar(spec, { render = render, image = photo_for(spec, "sidebar"),
    date = "11月23日", weekday = "星期一", time = "14:00", weather = "多雲　降雨 30%", temp = "22°C",
    lines = { "室內　26.4°C", "濕度　58%" } })
end

-- Half photo plus information (shared by a daytime photo frame and an evening dashboard on a 7.3 inch e-paper board): the data has the shape of the cards and hero_list of dashboard-type apps
local HOME_CARDS = {
  { title = "室溫", value = "26.4", unit = "°C", level = "ok", word = "舒適" },
  { title = "濕度", value = "78", unit = "%", level = "warn", word = "偏高" },
  { title = "燈", value = "2", unit = "盞亮著", level = "ok", word = "共 3 盞" },
  { title = "天氣", value = "22", unit = "°C", level = "ok", word = "多雲" },
}

DATA.photo_cards_left = function(spec)
  return weave.layout.photo_cards(spec, { render = render, edge = "left", cards = HOME_CARDS,
    image = photo_for(spec, "cards_left") })
end

DATA.photo_cards_top = function(spec)
  return weave.layout.photo_cards(spec, { render = render, edge = "top", cards = HOME_CARDS,
    image = photo_for(spec, "cards_top") })
end

DATA.photo_list = function(spec)
  return weave.layout.photo_list(spec, { render = render, image = photo_for(spec, "list"),
    date = "11月23日", weekday = "星期一", rows = {
      { label = "天氣", value = "22", unit = "°C", level = "ok", word = "多雲" },
      { label = "室內　溫度／濕度", value = "26.4", unit = "°C", level = "ok", value2 = "78", unit2 = "%", level2 = "warn" },
      { label = "燈", value = "2", unit = "盞亮著", level = "ok", word = "共 3 盞" },
      { label = "電量", value = "86", unit = "%", level = "ok" },
    } })
end

DATA.photo_hero = function(spec)
  return weave.layout.photo_hero(spec, { render = render, image = photo_for(spec, "hero"),
    title = "主機現況",
    hero = { title = "今天待辦", value = "3", unit = "件", level = "warn", lines = { "完成 2 件　延後 0 件" } },
    rows = {
      { label = "進行中", state = "2 件", level = "ok" },
      { label = "主機溫度", state = "58°C", level = "ok" },
      { label = "主機負載", state = "23%", level = "ok" },
      { label = "Hub 上線", state = "3 天 4 小時", level = "ok" },
    } })
end

-- Second round (the slow-refresh rule): a slow six-color panel updates at most every 30 minutes and a refresh takes 20 seconds, so only what stays true for hours to a day goes in:
-- the date, today and tomorrow's forecast (daily forecast data: condition, temperature = the high, templow, precipitation in mm; no probability of rain), a low battery, counters that need action.
-- Not the time, the current temperature, lights, host temperature or load. The sample values are taken from a real forecast.
local TODAY_CARD = { title = "今天", value = "26/19", unit = "°C", level = "ok", word = "多雲" }
local TOMORROW_CARD = { title = "明天", value = "20/16", unit = "°C", level = "ok", word = "雨" }
local RAIN_CARD = { title = "明天降雨", value = "4.1", unit = "mm", level = "warn", word = "記得帶傘" }
local DATE_CARD = { title = "11月", value = "23", unit = "日", level = "ok", word = "星期一" }

DATA.photo_cards_left2 = function(spec)
  return weave.layout.photo_cards(spec, { render = render, edge = "left", cards = { TODAY_CARD, TOMORROW_CARD, RAIN_CARD, DATE_CARD },
    image = photo_for(spec, "cards_left") })
end

DATA.photo_cards_top2 = function(spec)
  return weave.layout.photo_cards(spec, { render = render, edge = "top", cards = { TODAY_CARD, TOMORROW_CARD, RAIN_CARD, DATE_CARD },
    image = photo_for(spec, "cards_top") })
end

local FORECAST_ROWS = {
  { label = "今天", value = "26°/19°", level = "ok", word = "多雲" },
  { label = "明天", value = "20°/16°", level = "ok", word = "雨 4.1 mm" },
  { label = "週三", value = "19°/16°", level = "ok", word = "陰" },
  { label = "週四", value = "22°/17°", level = "ok", word = "多雲" },
}

DATA.photo_list2 = function(spec)
  return weave.layout.photo_list(spec, { render = render, image = photo_for(spec, "list"),
    date = "11月23日", weekday = "星期一", rows = FORECAST_ROWS })
end

DATA.photo_list2_lowbat = function(spec)       -- one more row only when the battery is below 20%
  local rows = { FORECAST_ROWS[1], FORECAST_ROWS[2], FORECAST_ROWS[3], { label = "電量", value = "15%", level = "bad", word = "請充電" } }
  return weave.layout.photo_list(spec, { render = render, image = photo_for(spec, "list"),
    date = "11月23日", weekday = "星期一", rows = rows })
end

-- Host summary (slow-refresh version): only counters that need action and running totals
DATA.photo_hero2 = function(spec)
  return weave.layout.photo_hero(spec, { render = render, image = photo_for(spec, "hero"),
    title = "主機現況",
    hero = { title = "今天待辦", value = "3", unit = "件", level = "warn" },
    rows = {
      { label = "今天完成", state = "12 件", level = "ok" },
      { label = "本週完成", state = "58 件", level = "ok" },
      { label = "今天失敗", state = "0 件", level = "ok" },
    } })
end

-- Daytime: a full-page photo with a small information overlay
local function overlay(corner, extra)
  return function(spec)
    local o = { render = render, corner = corner, image = photo_for(spec, "full"),
                date = "11月23日", weekday = "星期一", cond = "多雲", high = "26°", low = "19°" }
    for k, v in pairs(extra or {}) do o[k] = v end
    return weave.layout.photo_overlay(spec, o)
  end
end
local RAINY = { cond = "雨", high = "20°", low = "16°", rain = "降雨 4 mm" }
DATA.photo_overlay_br = overlay("br")
DATA.photo_overlay_tl = overlay("tl")
DATA.photo_overlay_bottom = overlay("bottom")
DATA.photo_overlay_br_lowbat = overlay("br", { alert = "電量 15%" })
DATA.photo_overlay_tl_rain = overlay("tl", RAINY)
DATA.photo_overlay_bottom_rain_lowbat = overlay("bottom", { cond = "雨", high = "20°", low = "16°", rain = "降雨 4 mm", alert = "電量 15%" })

DATA.card_grid = function(spec)
  return weave.layout.card_grid(spec, { render = render, cards = {
    { title = "室溫", value = "26.4", unit = "°C", level = "ok" },
    { title = "濕度", value = "78", unit = "%", level = "warn", word = "偏高" },
    { title = "空氣品質", value = "12", unit = "μg/m³", level = "ok" },
    { title = "燈", value = "3", unit = "盞亮著", level = "ok" },
    { title = "電量", value = "18", unit = "%", level = "bad", word = "偏低" },
    { title = "主機負載", value = "41", unit = "%", level = "ok" },
  } })
end

DATA.hero_list = function(spec)
  return weave.layout.hero_list(spec, { render = render,
    hero = { title = "客廳室溫", value = "26.4", unit = "°C", level = "ok", word = "舒適", lines = { "濕度　58%", "體感　27°C" } },
    title = "家裡現況",
    rows = {
      { label = "客廳燈", state = "開著", level = "ok" }, { label = "冷氣", state = "26°C 運轉", level = "ok" },
      { label = "空氣清淨機", state = "自動", level = "ok" }, { label = "洗衣機", state = "關閉" },
      { label = "排程進度", state = "7／12", level = "warn" }, { label = "大門", state = "未上鎖", level = "bad" },
    } })
end

DATA.bar_panel = function(spec)
  return weave.layout.bar_panel(spec, { render = render, title = "AI 額度", right = "更新 14:00", rows = {
    { label = "Claude 5 小時", value = 94, value_text = "94%", detail = "還有 4 小時 20 分", level = "ok" },
    { label = "Claude 本週", value = 58, value_text = "58%", detail = "週四重置", level = "ok" },
    { label = "Codex 本週", value = 23, value_text = "23%", detail = "週五重置", level = "warn" },
    { label = "Gemini 今日", value = 8, value_text = "8%", detail = "1 小時後重置", level = "bad" },
    { label = "Kimi 本月", value = 71, value_text = "71%", detail = "12 月 1 日重置", level = "ok" },
  } })
end

DATA.today = function(spec)
  return weave.layout.today(spec, { render = render, date = "11月23日", weekday = "星期一", items = {
    { time = "09:30", text = "牙醫回診", next = true }, { time = "12:00", text = "和媽媽吃午餐" },
    { time = "15:00", text = "週會（線上）" }, { time = "19:30", text = "接小孩下課" },
  }, reminder = "提醒：今晚倒垃圾（資源回收日）" })
end

local build = DATA[which]
if not build then weave.log("unknown layout:", tostring(which)) return end

for _, s in ipairs(screens) do
  local scene, info = build(s.spec)
  local res = s:show(scene)
  if res.ok then
    weave.log(which, "shown", tostring(info.shown))
  else
    weave.log("the screen refused the scene:", tostring(res.error))
  end
end
