-- 待機頁：日期、大數字時鐘（96 px）、「時間每 10 分鐘更新一次」，下面沿用首頁小工具的快照（同一份快照，格子不另外排）；
-- 沒有資料的（行事曆、待辦、主機狀態）不畫、不放假資料。下方一條「滑動解鎖 ›」滑桿（滑塊在左端），最下面一行右下角電量。
-- 回到原來那一頁由系統做：觸控要握住滑塊往右拖到底才解鎖（輕點、短拖、別處的拖、往左或上下的拖都不算，不小心碰到不會解鎖），實體鍵按任何一顆照舊回去。
-- 手勢在系統層（C）判斷（ew_swipe.c），所以滑桿的矩形是和 ew_swipe.h 的 EW_SLIDER_* 一致的固定常數（下面的 SLIDER；tests/test_ew_swipe.py 會比對兩邊）。
-- 這個 app 自己不收觸控、不重畫；light sleep 每 10 分鐘醒來時系統重開這一頁，時鐘就更新了（節點只局部刷新有變的那一塊）。
local weave = require "weave"
local sysui = require "sysui"

local ui = sysui.new(weave.need("screen"), weave.need("text"))
local widget = weave.need("widget")
local status = weave.need("status")
local clock = weave.need("clock")

local LEFT, ELEM_BUDGET = 20, 80
local SLIDER = { x = 32, y = 668, w = 416, h = 64 }       -- 軌道；必須等於 ew_swipe.h 的 EW_SLIDER_X／Y／W／H（W 是 480 減兩邊各 32）
local KNOB = 56                                            -- 滑塊（實心圓角方塊），在軌道左端、四周留 4 px

local function draw_once()
  ui.els = {}
  local date = sysui.date_text(clock)
  local c = clock and clock:now() or nil
  if date then ui:draw_text(32, 36, date, 16) end
  local t = sysui.clock_text(clock)
  if t ~= "" then ui:draw_text(28, 62, t, 96) end
  local y = 190
  ui:draw_text(32, y, "時間每 10 分鐘更新一次（墨水屏省電）", 16)
  ui:rect(32, y + 36, ui.W - 64, 3, { filled = true })
  local top = y + 56
  local entries = sysui.load_widgets(widget)
  local pages = sysui.pack_cells(entries, LEFT, top, SLIDER.y - 12, ELEM_BUDGET)
  local st = status and status:get() or {}
  local now = (c and c.ok and c.source ~= "none") and c.epoch or nil
  local tz = c and c.tz_offset_min or 0
  for _, cell in ipairs(pages[1] and pages[1].cells or {}) do
    local e = cell.entry
    ui:draw_cell(cell, { remote_off = e.remote and not st.hub, stamp = sysui.stamp_text(e, now, tz, st.hub) })
  end
  -- 滑桿：圓角軌道＋左端實心滑塊（白色箭頭）＋置中的「滑動解鎖 ›」。不做拖動中的動畫（墨水屏）：拖到底系統就解鎖。
  ui:rect(SLIDER.x, SLIDER.y, SLIDER.w, SLIDER.h, { radius = 8 })       -- 圓角半徑上限是 8（契約的 rect.radius 0–8）
  local kx, ky = SLIDER.x + (SLIDER.h - KNOB) // 2, SLIDER.y + (SLIDER.h - KNOB) // 2
  ui:rect(kx, ky, KNOB, KNOB, { radius = 8, filled = true })
  ui:icon("chevron_right", kx + (KNOB - 8) // 2, ky + (KNOB - 16) // 2, "white")
  ui:draw_text(SLIDER.x + SLIDER.w // 2, SLIDER.y + (SLIDER.h - 20) // 2, "滑動解鎖 ›", 20, { center = true })
  if st.ok and st.battery and st.battery >= 0 then
    local w = ui:draw_text(0, ui.H - 36, st.battery .. "%", 16, { right = ui.W - 32 })
    ui:battery(ui.W - 32 - w - 8, ui.H - 27, st.battery)
  end
  ui:flush()
end

local function draw() ui:redraw(draw_once) end
draw()
weave.every(600, draw)      -- 接著 USB 不進 light sleep 時，這一頁自己每 10 分鐘更新一次時鐘
