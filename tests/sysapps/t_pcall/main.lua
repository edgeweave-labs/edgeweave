local weave = require "weave"
local nextk = weave.need("next")
nextk:on("event", function(e)
  if e == "click" then while true do pcall(function() while true do end end) end end
end)
