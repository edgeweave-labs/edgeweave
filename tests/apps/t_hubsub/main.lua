local weave = require "weave"
local screen, temp = weave.need("screen"), weave.need("temp")
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
weave.log("hubsub node=" .. tostring(temp.node) .. " id=" .. tostring(temp.id) .. " online=" .. tostring(temp.online))
temp:on("value", function(v) weave.log("hubsub value=" .. tostring(v)) end)
temp:on_link(function(online) weave.log("hubsub link online=" .. tostring(online)) end)
