local weave = require "weave"
local screen, sk, nextk = weave.need("screen"), weave.need("softkeys"), weave.need("next")
sk:set({ k2 = "完成", k3 = "下一題" })
screen:show({ background = "white", elements = { { kind = "rect", x = 20, y = 20, w = 100, h = 60, color = "black", filled = true } } })
nextk:on("event", function(e) weave.log("global NEXT " .. e) end)
