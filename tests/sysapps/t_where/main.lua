local weave = require "weave"
weave.log("where screen=" .. tostring(weave.need("screen") ~= nil) .. " huge=" .. tostring(weave.need("huge")) .. " home=" .. tostring(weave.need("nobtn")))
