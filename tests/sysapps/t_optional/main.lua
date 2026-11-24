local weave = require "weave"
local ha = weave.need("ha")
local r = ha:get({ entity_ids = { "sensor.x" } })
weave.log("ha online=" .. tostring(ha.online) .. " ok=" .. tostring(r.ok) .. " error=" .. tostring(r.error))
