-- 測試用：每次啟動發布一張 small 快照（內容是 weave.settings.mark 之類不重要，用固定的字）；NEXT 發布一張 wide（h 90），PREV 清掉。
local weave = require "weave"
local widget, text = weave.need("widget"), weave.need("text")
local nextk, prevk = weave.need("next"), weave.need("prev")
local function mask(str, px)
  local r = text:render(str, px, 200)
  return { kind = "mask", x = 10, y = 10, w = r.w, h = r.h, color = "black", bits = r.bits }
end
local r = widget:publish("small", { background = "white", elements = { mask("今日", 28),
  { kind = "rect", x = 10, y = 60, w = 100, h = 6, color = "black", filled = true } } })
weave.log("publish small ok=" .. tostring(r.ok) .. " " .. tostring(r.error or ""))
if nextk then nextk:on("event", function(e)
  if e ~= "click" then return end
  local w = widget:publish("wide", { background = "white", elements = { mask("整排的小工具", 28) } }, 90)
  weave.log("publish wide ok=" .. tostring(w.ok) .. " " .. tostring(w.error or ""))
end) end
if prevk then prevk:on("event", function(e)
  if e ~= "click" then return end
  local c = widget:clear()
  weave.log("clear ok=" .. tostring(c.ok))
end) end
