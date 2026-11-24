local weave = require "weave"
local screen, app, clock, net, touch = weave.need("screen"), weave.need("app"), weave.need("clock"), weave.need("net"), weave.need("touch")
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
local me = app:get()
weave.log(string.format("info id=%s system=%s chrome=%s min=%s max=%s", me.id, tostring(me.system), me.chrome, tostring(me.refresh_min_seconds), tostring(me.refresh_max_seconds)))
app:on("foreground", function(e) weave.log("foreground " .. e.reason .. " runs=" .. tostring(weave.store.get("runs"))) end)
app:on("background", function(e)
  weave.store.set("runs", (weave.store.get("runs") or 0) + 1)
  weave.log("background " .. e.reason)
  screen:show({ background = "white", elements = {} })     -- 這一輪的呼叫不會被執行
  weave.log("after background call")
end)
clock:on("minute", function(t) weave.log(string.format("minute %02d:%02d", t.h, t.mi)) end)
net:on("synced", function(e) weave.log("synced requests=" .. e.requests .. " failed=" .. e.failed) end)
local on = false
touch:on("event", function(t)
  if t.kind ~= "tap" then return end
  if t.y >= 400 then
    local r = app:keep_awake(9999)
    weave.log("keep_awake " .. tostring(r.ok) .. " " .. tostring(r.seconds))
    return
  end
  on = not on
  local r = app:keep_awake(on and 300 or 0)
  weave.log("keep_awake " .. tostring(r.ok) .. " " .. tostring(r.seconds))
end)
