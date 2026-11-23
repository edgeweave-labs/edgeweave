local weave = require "weave"
local nextk = weave.need("next")
nextk:on("event", function(e)
  if e == "click" then local t = {} while true do t[#t + 1] = string.rep("x", 1000) .. #t end end
end)
