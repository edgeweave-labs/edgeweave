local weave = require "weave"
local screen, touch = weave.need("screen"), weave.need("touch")
local n = 0
local function draw()
  n = n + 1
  screen:show({ background = "white", elements = {
    { kind = "rect", x = 20 + (n % 10) * 20, y = 20, w = 40, h = 40, color = "black", filled = true } } })
end
draw()
touch:on("event", function(t) if t.kind == "tap" then draw() end end)
