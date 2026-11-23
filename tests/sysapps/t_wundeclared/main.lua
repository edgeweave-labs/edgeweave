local weave = require "weave"
local widget = weave.need("widget")
local r = widget:publish("small", { background = "white", elements = {} })
weave.log("undeclared publish ok=" .. tostring(r.ok) .. " " .. tostring(r.error or ""))
