local weave = require "weave"
local n = 0
weave.every(1, function() n = n + 1 weave.log("tick " .. n) end)
