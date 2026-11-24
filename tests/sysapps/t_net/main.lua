local weave = require "weave"
local screen, http, net, touch = weave.need("screen"), weave.need("http"), weave.need("net"), weave.need("touch")
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
local function show(tag, r)
  weave.log(string.format("%s ok=%s status=%s body=%s err=%s trunc=%s hdr=%s", tag, tostring(r.ok), tostring(r.status), tostring(r.body), tostring(r.error), tostring(r.truncated), tostring(r.headers)))
end
local s = net:get()
weave.log(string.format("net link=%s online=%s hub=%s last_sync=%d", s.link, tostring(s.online), tostring(s.hub), s.last_sync))
net:on("changed", function(v) weave.log("changed " .. v.link) end)
touch:on("event", function(t)
  if t.kind ~= "tap" then return end
  if t.y < 250 then
    show("get", http:get("http://sim.test/hello", 5, 1024))
  elseif t.y < 500 then
    show("post", http:request("POST", "http://sim.test/post", "X-Test: 1", "payload", 7, 4))
  elseif t.x < 240 then
    show("bad", http:request("FETCH", "ftp://nope"))
    show("badurl", http:get("ftp://nope"))
    show("nohost", http:get("http://nowhere.test/"))
  else
    local left = 3
    for i = 1, 3 do
      weave.every(0.001, function() end)   -- 其他回呼照常跑
    end
    local co = {}
    for i = 1, 3 do
      local r = http:get("http://sim.test/hello")
      weave.log("burst " .. i .. " " .. tostring(r.status))
    end
  end
end)
