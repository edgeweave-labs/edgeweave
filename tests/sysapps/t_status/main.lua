local weave = require "weave"
local screen, status = weave.need("screen"), weave.need("status")
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
status:on("changed", function(v) weave.log("status changed wifi=" .. tostring(v.wifi) .. " hub=" .. tostring(v.hub)) end)
weave.log("status ready")
