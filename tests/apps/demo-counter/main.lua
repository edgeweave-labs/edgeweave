local weave = require "weave"
local screens = weave.need("screen")
local counter = weave.need("counter")
local r = counter:bump()
for _, s in ipairs(screens) do
  s:show({ background = s.spec.palette[1], elements = { { kind = "text", x = 2, y = 2, text = "n=" .. r.reading.count, tier = "small", color = s.spec.palette[2] } } })
end
