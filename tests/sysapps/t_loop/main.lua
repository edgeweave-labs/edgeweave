local weave = require "weave"
local nextk = weave.need("next")
weave.log("loop ready")
nextk:on("event", function(e) if e == "click" then while true do end end end)
