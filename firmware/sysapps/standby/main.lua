-- The lock screen page: below the clock block, the same widget snapshots as the home page (one snapshot, the cells are not laid out again) except the ones that describe the device in use (`live`: the local status card, see below); nothing is drawn for a widget that has no data.
-- Under them a slider "滑動解鎖 ›" (the knob at the left end), and at the very bottom right the battery.
-- The clock block (the date line with the time of the last sync, and the big time) is NOT drawn here: the system owns it (firmware/ew_system/lockscreen.c adds it to every scene of this page and redraws it every minute without
-- running this app). The page is drawn once when the lock begins and again after a sync window brought new data (the system starts the app again).
-- Going back to the previous page is the system's: a drag of the knob to the right end unlocks (a tap, a short drag, a drag elsewhere do nothing), and so does a short press of the power key; no other key does anything.
-- The gesture is judged in C (ew_swipe.c), so the slider rectangle is a set of fixed constants that agree with EW_SLIDER_* in firmware/ew_system/metalio/metalio_shell.h (SLIDER below; tests/test_ew_swipe.py compares both).
-- The app itself takes no touch.
local weave = require "weave"
local UI = weave.ui

local ui = UI.new(weave.need("screen"), weave.need("text"))
local widget = weave.need("widget")
local status = weave.need("status")
local net = weave.need("net")
local clock = weave.need("clock")

local LEFT, ELEM_BUDGET = 20, 80
local SLIDER = { x = 32, y = 668, w = 416, h = 64 }       -- 軌道；必須等於 metalio_shell.h 的 EW_SLIDER_X／Y／W／H（W 是 480 減兩邊各 32）
local KNOB = 56                                            -- 滑塊（實心圓角方塊），在軌道左端、四周留 4 px

local function draw_once()
  ui.els = {}
  local c = clock and clock:now() or nil
  local y = 186
  ui:rect(32, y, ui.W - 64, 3, { filled = true })
  local top = y + 20
  local entries = {}
  for _, e in ipairs(UI.load_widgets(widget)) do
    if not e.live then entries[#entries + 1] = e end      -- 說「使用中的裝置狀態」的小格（本機）鎖著時沒有意義：鎖定畫面的連線資訊是系統畫的「同步 hh:mm」
  end
  local pages = UI.pack_cells(entries, LEFT, top, SLIDER.y - 12, ELEM_BUDGET)
  local st = status and status:get() or {}
  local nst = net and net:get() or {}
  local now = (c and c.ok and c.source ~= "none") and c.epoch or nil
  local tz = c and c.tz_offset_min or 0
  for _, cell in ipairs(pages[1] and pages[1].cells or {}) do
    local e = cell.entry
    ui:draw_cell(cell, { remote_off = e.remote and not nst.hub, stamp = UI.stamp_text(e, now, tz, nst.hub) })
  end
  -- 滑桿：圓角軌道＋左端實心滑塊（白色箭頭）＋置中的「滑動解鎖 ›」。不做拖動中的動畫（墨水屏）：拖到底系統就解鎖。
  ui:rect(SLIDER.x, SLIDER.y, SLIDER.w, SLIDER.h, { radius = 8 })       -- 圓角半徑上限是 8（契約的 rect.radius 0–8）
  local kx, ky = SLIDER.x + (SLIDER.h - KNOB) // 2, SLIDER.y + (SLIDER.h - KNOB) // 2
  ui:rect(kx, ky, KNOB, KNOB, { radius = 8, filled = true })
  ui:icon("chevron_right", kx + (KNOB - 8) // 2, ky + (KNOB - 16) // 2, "white")
  ui:text(SLIDER.x + SLIDER.w // 2, SLIDER.y + (SLIDER.h - 20) // 2, "滑動解鎖 ›", 20, { center = true })
  if st.ok and st.battery and st.battery >= 0 then
    local w = ui:text(0, ui.H - 36, st.battery .. "%", 16, { right = ui.W - 32 })
    ui:battery(ui.W - 32 - w - 8, ui.H - 27, st.battery)
  end
  ui:flush()
end

local function draw() ui:redraw(draw_once) end
draw()
