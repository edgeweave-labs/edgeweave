local weave = require "weave"
local screen, nextk = weave.need("screen"), weave.need("next")
local on = false
local function draw()
  screen:show({ background = "white", elements = {
    { kind = "rect", x = 20, y = 20, w = 100, h = 60, color = "black", filled = true },
    { kind = "rect", x = 300, y = 500, w = 60, h = 40, color = on and "black" or "white", filled = true } } })
end
draw()
nextk:on("event", function(e)
  if e == "click" then on = not on draw() end
end)
