local weave = require "weave"
local function state(c)
  if c == nil then return "nil" end
  return c.online and "online" or "offline"
end
weave.log("where screen=" .. state(weave.need("screen")) .. " huge=" .. state(weave.need("huge")) .. " home=" .. state(weave.need("nobtn")))
