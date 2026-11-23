local weave = require "weave"
local screen, text = weave.need("screen"), weave.need("text")
local nextk, side, touch = weave.need("next"), weave.need("side"), weave.need("touch")
local r = text:render("你好，世界", 28, 400)
screen:show({ background = "white", elements = {
  { kind = "rect", x = 10, y = 10, w = 100, h = 100, color = "black", filled = true },
  { kind = "mask", x = 20, y = 140, w = r.w, h = r.h, color = "black", bits = r.bits } } })
weave.log("hello ready")
if nextk then nextk:on("event", function(e) weave.log("next " .. e) end) end
if side then side:on("event", function(e) weave.log("side " .. e) end) end
if touch then touch:on("event", function(t) weave.log("touch " .. t.kind .. " " .. t.x .. " " .. t.y) end) end
