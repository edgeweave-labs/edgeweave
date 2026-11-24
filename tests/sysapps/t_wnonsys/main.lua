local weave = require "weave"
local widget, notify = weave.need("widget"), weave.need("notify")
local a = widget:list()
local b = widget:place("x", 1)
local c = notify:post("update", "偷發的系統更新通知")
local d = notify:count()
weave.log("nonsys list ok=" .. tostring(a.ok) .. " place ok=" .. tostring(b.ok) .. " post ok=" .. tostring(c.ok) .. " count ok=" .. tostring(d.ok))
