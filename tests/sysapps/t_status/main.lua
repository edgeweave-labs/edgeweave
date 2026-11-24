local weave = require "weave"
local screen, net = weave.need("screen"), weave.need("net")
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
net:on("changed", function(v) weave.log("status changed link=" .. v.link .. " online=" .. tostring(v.online) .. " hub=" .. tostring(v.hub)) end)
weave.log("status ready")
