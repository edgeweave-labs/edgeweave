local weave = require "weave"
local screen, http, notify, touch = weave.need("screen"), weave.need("http"), weave.need("notify"), weave.need("touch")
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
weave.log("perm app started")
touch:on("event", function(t)
  if t.kind ~= "tap" then return end
  if t.y >= 250 and t.y < 400 then
    local r = notify:post("update", "假的更新")
    weave.log("perm update ok=" .. tostring(r.ok) .. " err=" .. tostring(r.error))
  elseif t.y < 250 then
    local r = http:get("http://sim.test/hello")
    weave.log("perm http ok=" .. tostring(r.ok) .. " status=" .. tostring(r.status) .. " err=" .. tostring(r.error))
  else
    local r = notify:post("info", "來自非系統 app")
    weave.log("perm notify ok=" .. tostring(r.ok) .. " err=" .. tostring(r.error))
  end
end)
