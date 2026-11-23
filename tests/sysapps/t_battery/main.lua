local weave = require "weave"
weave.need("bat"):on("value", function(v) weave.log("battery " .. tostring(v)) end)
