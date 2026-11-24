-- 待機頁：日期、大數字時鐘（96 px）、「時間每 10 分鐘更新一次」，下面沿用首頁小工具的快照（同一份快照，格子不另外排）；
-- 沒有資料的（行事曆、待辦、主機狀態）不畫、不放假資料。右下角電量、左下角「↑ 往上滑解鎖」。
-- 回到原來那一頁由系統做：觸控要往上滑才解鎖（輕點、短拖、橫拖都不算，不小心碰到不會解鎖；手勢在系統層 ew_swipe.c），實體鍵按任何一顆照舊回去。
-- 這個 app 自己不收觸控、不重畫；light sleep 每 10 分鐘醒來時系統重開這一頁，時鐘就更新了（節點只局部刷新有變的那一塊）。
local weave = require "weave"
local sysui = require "sysui"

local ui = sysui.new(weave.need("screen"), weave.need("text"))
local widget = weave.need("widget")
local status = weave.need("status")
local clock = weave.need("clock")

local LEFT, ELEM_BUDGET = 20, 80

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
  local pages = sysui.pack_cells(entries, LEFT, top, ui.H - 60, ELEM_BUDGET)
  local st = status and status:get() or {}
  local now = (c and c.ok and c.source ~= "none") and c.epoch or nil
  local tz = c and c.tz_offset_min or 0
  for _, cell in ipairs(pages[1] and pages[1].cells or {}) do
    local e = cell.entry
    ui:draw_cell(cell, { remote_off = e.remote and not st.hub, stamp = sysui.stamp_text(e, now, tz, st.hub) })
  end
  local iw = ui:icon("chevron_up", 32, ui.H - 33, "black")
  ui:draw_text(32 + iw + 8, ui.H - 36, "往上滑解鎖", 16)
  if st.ok and st.battery and st.battery >= 0 then
    local w = ui:draw_text(0, ui.H - 36, st.battery .. "%", 16, { right = ui.W - 32 })
    ui:battery(ui.W - 32 - w - 8, ui.H - 27, st.battery)
  end
  ui:flush()
end

local function draw() ui:redraw(draw_once) end
draw()
weave.every(600, draw)      -- 接著 USB 不進 light sleep 時，這一頁自己每 10 分鐘更新一次時鐘
