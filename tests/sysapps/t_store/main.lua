local weave = require "weave"
local screen, touch = weave.need("screen"), weave.need("touch")
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
local n = (weave.store.get("n") or 0) + 1
weave.store.set("n", n)
weave.store.set("doc", { title = "筆記", items = { "a", "b" }, done = false })
weave.log("store n=" .. n .. " limit=" .. tostring(weave.store.limit()) .. " title=" .. tostring(weave.store.get("doc").title))
touch:on("event", function(t)
  if t.kind ~= "tap" then return end
  if t.y < 400 then
    local ok, err = weave.store.set("big", string.rep("x", 9000))
    weave.log("big1 " .. tostring(ok) .. " " .. tostring(err))
    local ok2, err2 = weave.store.set("big2", string.rep("y", 9000))
    weave.log("big2 " .. tostring(ok2) .. " " .. tostring(err2))
  else
    weave.store.set("big", nil)
    weave.log("deleted big, used=" .. weave.store.used())
  end
end)
