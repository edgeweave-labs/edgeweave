local weave = require "weave"
local screen, notify, haptic, touch = weave.need("screen"), weave.need("notify"), weave.need("haptic"), weave.need("touch")
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
weave.log("haptic " .. (haptic and "present" or "absent"))
touch:on("event", function(t)
  if t.kind ~= "tap" then return end
  if t.y < 250 then
    local r = notify:post("info", "你好", "內文")
    weave.log("post info ok=" .. tostring(r.ok) .. " id=" .. tostring(r.id) .. " err=" .. tostring(r.error))
  elseif t.y < 500 then
    local r = notify:post("decide", "需要決定", "選一個")
    weave.log("post decide ok=" .. tostring(r.ok) .. " id=" .. tostring(r.id))
    local u = notify:post("update", "假的更新")
    weave.log("post update ok=" .. tostring(u.ok) .. " err=" .. tostring(u.error))
  elseif t.x < 240 then
    local r = notify:clear()
    weave.log("clear removed=" .. tostring(r.removed))
  else
    local r = haptic and haptic:play(60) or { ok = false, error = "none" }
    weave.log("play ok=" .. tostring(r.ok))
    local r2 = haptic and haptic:play(0) or { ok = false, error = "none" }
    weave.log("play0 ok=" .. tostring(r2.ok) .. " err=" .. tostring(r2.error))
  end
end)
