local weave = require "weave"
local UI = weave.ui
local ui = UI.new(weave.need("screen"), weave.need("text"))
local chrome, touch = weave.need("chrome"), weave.need("touch")

-- 自訂圖示：48×48，左上到右下的斜線（每列 6 位元組）
local rows = {}
for y = 0, 47 do
  local bytes = { 0, 0, 0, 0, 0, 0 }
  bytes[y // 8 + 1] = 0x80 >> (y % 8)
  rows[#rows + 1] = string.char(table.unpack(bytes))
end
local custom = { name = "斜", mark = "斜", icon = table.concat(rows) }

local value = 5
local function draw()
  local rect = chrome:get().rect
  ui:clear_hotspots()
  ui.els = {}
  local y = rect.y + 8
  y = y + ui:section(20, y, "清單")
  y = y + ui:row(20, y, 440, "網路", "Wi-Fi", { fn = function() weave.log("row") end })
  y = y + ui:kv(20, y, 440, "版本", "v1", true)
  y = y + ui:choice(20, y, 440, "殘影清除", { "少", "平衡", "多" }, 2, function(i) weave.log("pick " .. i) end)
  y = y + ui:toggle(20, y, 440, "震動", true, function(on) weave.log("toggle " .. tostring(on)) end)
  y = y + ui:stepper(20, y, 440, "數量", value, "個", 0, 10, 1, function(v) weave.log("stepper " .. v) value = v end)
  y = y + 4 + ui:button(20, y, 200, 52, "確定", { fn = function() weave.log("button") end })
  ui:app_icon({ name = "測試", mark = "測" }, 20, y + 12)         -- 沒有圖示：預設圖示
  ui:app_icon(custom, 100, y + 12)                                  -- 有圖示：照畫
  ui:page_mark(2, 3, 460, y + 20)
  weave.log("hotspots " .. #ui.hot .. " end_y=" .. y)
  ui:flush()
end

draw()
touch:on("event", function(t)
  if t.kind ~= "tap" then return end
  local r = ui:tap(t.x, t.y)
  weave.log("tap " .. t.x .. "," .. t.y .. " -> " .. tostring(r and r.id or "none"))
end)
