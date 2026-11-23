local weave = require "weave"
local hs, nextk = weave.need("hs"), weave.need("next")
nextk:on("event", function(e)
  if e == "click" then
    local r = hs:read()
    weave.log("read ok=" .. tostring(r.ok) .. " error=" .. tostring(r.error))
  end
end)
weave.log("remote ready online=" .. tostring(hs.online))
