local weave = require "weave"
local widget = weave.need("widget")
local r = widget:publish("small", { background = "white", elements = {
  { kind = "rect", x = 0, y = 0, w = 50, h = 10, color = "black", filled = true },
  { kind = "rect", x = 200, y = 0, w = 30, h = 10, color = "black", filled = true } } })
weave.log("bad publish ok=" .. tostring(r.ok) .. " " .. tostring(r.error or ""))
local r2 = widget:publish("small", { background = "white", elements = {
  { kind = "polyline", points = { 0, 0, 214, 10 }, stroke = 1, color = "black" } } })
weave.log("bad polyline ok=" .. tostring(r2.ok) .. " " .. tostring(r2.error or ""))
