local weave = require "weave"
local screen, fw = weave.need("screen"), weave.need("fw")
local a = screen:snapshot()
local b = fw:rescue()
local c = fw:status()
weave.log("snapshot ok=" .. tostring(a.ok) .. " " .. tostring(a.error))
weave.log("rescue ok=" .. tostring(b.ok) .. " " .. tostring(b.error))
weave.log("status ok=" .. tostring(c.ok))
