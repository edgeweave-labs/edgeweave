-- 編輯首頁（骨架）：首頁上每一格小工具可以上移、下移、拿掉；「還可以加的」列出宣告了小工具、但沒放在首頁上的 App；恢復預設、完成。
-- 長按首頁空白處進來。全部靠觸控；超過一頁（5 格）時中鍵／右鍵翻頁。左鍵（回首頁）由系統攔截。
local weave = require "weave"
local sysui = require "sysui"
local L = weave.layout

local ui = sysui.new(weave.need("screen"), weave.need("text"))
local apps = weave.need("apps")
local widget = weave.need("widget")
local touch = weave.need("touch")
local nextk, prevk = weave.need("next"), weave.need("prev")

local LEFT, ROW_H, ROW_GAP, TOP = 20, 56, 8, 104
local PER_PAGE = 5
local SIZE_TEXT = { small = "小格", wide = "整排" }

local pager = L.pager({ total = 0, per_page = PER_PAGE })
local regions = {}

local function act(fn)
  local r = fn()
  if not r.ok then weave.log("編輯首頁：" .. tostring(r.error)) end
end

local function draw_once()
  local r = widget:list()
  local shown, spare = {}, {}
  for _, w in ipairs(r.ok and r.widgets or {}) do
    if w.shown and w.has then shown[#shown + 1] = w          -- 首頁上現在有的
    elseif not w.shown then spare[#spare + 1] = w end        -- 拿掉的（宣告了 [widget] 但沒放在首頁上）；還沒發布過快照的不列
  end
  pager:set_total(#shown)
  regions = {}
  ui.els = {}
  -- 頂端黑條
  ui:rect(0, 0, ui.W, 36, { filled = true })
  ui:draw_text(16, 8, "編輯首頁", 16, { color = "white" })
  ui:draw_text(0, 8, "點「完成」離開", 16, { right = ui.W - 16, color = "white" })
  ui:draw_text(LEFT, 46, "長按首頁空白處進來。點一格的按鈕可以換位置或拿掉；小工具由各個 App 提供。", 16, { max_width = ui.W - 2 * LEFT })

  local first, last = pager:range()
  local y = TOP
  for i = first, last do
    local w = shown[i]
    ui:frame(LEFT, y, ui.W - 2 * LEFT, ROW_H)
    ui:draw_text(LEFT + 14, y + 16, tostring(i), 16)
    ui:draw_text(LEFT + 44, y + 4, w.name, 16, { max_width = 170 })
    ui:draw_text(LEFT + 44, y + 28, (SIZE_TEXT[w.size] or "") .. (w.remote and " · 遠端" or ""), 16)
    local bx = ui.W - LEFT - 3 * 44 - 2 * 6 - 6
    local labels = { { "↑", "up" }, { "↓", "down" }, { "×", "remove" } }
    for k, lb in ipairs(labels) do
      local x = bx + (k - 1) * 50
      local filled = lb[2] == "remove"
      ui:rect(x, y + 6, 44, 44, { filled = filled, radius = 6 })
      if not filled then ui:rect(x + 1, y + 7, 42, 42, { radius = 5 }) end
      local m = ui:mask(lb[1], 28)
      ui:draw_text(x + 22, y + 6 + (44 - (m and m.h or 28)) // 2, lb[1], 28, { center = true, color = filled and "white" or "black" })
      regions[#regions + 1] = { x = x, y = y + 6, w = 44, h = 44, id = lb[2], app = w.app, z = 2 }
    end
    y = y + ROW_H + ROW_GAP
  end
  if #shown == 0 then ui:draw_text(LEFT, TOP + 10, "首頁上沒有小工具。", 16) y = y + 40 end
  if pager:pages() > 1 then ui:draw_text(0, y - 4, pager.page .. " / " .. pager:pages() .. "（中鍵、右鍵翻頁）", 16, { right = ui.W - LEFT }) end

  local sy = y + 24
  ui:draw_text(LEFT, sy, "還可以加的", 16)
  local x, ay = LEFT, sy + 30
  if #spare == 0 then
    ui:draw_text(LEFT, ay + 6, "沒有了", 16)
  end
  for _, w in ipairs(spare) do
    local label = "＋ " .. w.name
    local m = ui:mask(label, 16)
    local bw = (m and m.w or 80) + 28
    if x + bw > ui.W - LEFT then x, ay = LEFT, ay + 56 end
    ui:dashed(x, ay, bw, 48)
    ui:draw_text(x + 14, ay + 14, label, 16)
    regions[#regions + 1] = { x = x, y = ay, w = bw, h = 48, id = "add", app = w.app, z = 2 }
    x = x + bw + 8
  end

  local by = ui.H - 14 - 52
  local half = (ui.W - 2 * LEFT - 10) // 2
  ui:frame(LEFT, by, half, 52)
  ui:draw_text(LEFT + half // 2, by + 16, "恢復預設", 16, { center = true })
  regions[#regions + 1] = { x = LEFT, y = by, w = half, h = 52, id = "reset", z = 2 }
  ui:rect(LEFT + half + 10, by, half, 52, { filled = true, radius = 8 })
  ui:draw_text(LEFT + half + 10 + half // 2, by + 16, "完成", 16, { center = true, color = "white" })
  regions[#regions + 1] = { x = LEFT + half + 10, y = by, w = half, h = 52, id = "done", z = 2 }
  ui:flush()
end

local function draw() ui:redraw(draw_once) end
draw()

if nextk then nextk:on("event", function(e) if pager:key("next", e) then draw() end end) end
if prevk then prevk:on("event", function(e) if pager:key("prev", e) then draw() end end) end
if touch then
  touch:on("event", function(t)
    if t.kind ~= "tap" then return end
    local r = L.hit(regions, t.x, t.y)
    if not r then return end
    if r.id == "up" then act(function() return widget:place(r.app, -1) end)
    elseif r.id == "down" then act(function() return widget:place(r.app, 1) end)
    elseif r.id == "remove" then act(function() return widget:place(r.app, 0, false) end)
    elseif r.id == "add" then act(function() return widget:place(r.app, 0, true) end)
    elseif r.id == "reset" then act(function() return widget:reset() end)
    elseif r.id == "done" then apps:launch("home") return end
    draw()
  end)
end
