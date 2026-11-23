local weave = require "weave"
local widget = weave.need("widget")
local els = {}
for i = 1, 4 do
  els[i] = { kind = "mask", x = 0, y = 0, w = 440, h = 160, color = "black", bits = string.rep("\0", 55 * 160) }
end
local r = widget:publish("wide", { background = "white", elements = els }, 160)
weave.log("big publish ok=" .. tostring(r.ok) .. " " .. tostring(r.error or ""))
