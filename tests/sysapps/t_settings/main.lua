local weave = require "weave"
local set = weave.need("settings")
local touch = weave.need("touch")
local screen = weave.need("screen")
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 120, h = 80, color = "black", filled = true } } })   -- 有一頁畫過，「清除殘影」才有東西整頁刷新
local function show(tag, s)
  weave.log(tag .. " sort=" .. tostring(s.sort) .. " sound=" .. tostring(s.sound) .. " every=" .. tostring(s.every) ..
    " title=" .. tostring(s.title) .. " legacy=" .. tostring(s.legacy_plain))
end
show("settings", weave.settings)
weave.on_settings(function(s) show("settings event", s) end)

local function res(tag, r) weave.log(tag .. " -> " .. tostring(r.ok) .. " " .. tostring(r.error)) end

-- 觸控的列（y 每 100 一列）選動作：這樣測試只要點不同的位置
local rows = {
  function(x) if x < 240 then res("set sort", set:app_set("t_settings", "sort", "加入順序"))
              else res("set every", set:app_set("t_settings", "every", 99)) end end,
  function() res("set vol", set:set("vol", "調音量")) end,
  function() res("clear afterimage", set:clear_afterimage()) end,
  function() res("set afterimage", set:set("afterimage", "多")) end,
  function() res("set standby", set:set("standby", "10 分鐘")) end,
  function() res("set notify", set:set("notify", "不震")) end,
  function() res("set home", set:app_home("t_settings", true)) end,
  function() res("reset", set:app_reset("t_settings")) end,
  function() res("set other", set:app_set("about", "x", 1)) end,
  function() res("set bogus", set:set("vol", "亂寫")) end,
  function()
    local r = set:info()
    weave.log("reboots24 " .. tostring(r.reboots_24h))
    r = set:app("t_settings")
    local p = {}
    for _, e in ipairs(r.perms or {}) do p[#p + 1] = e.label .. "=" .. e.value end
    weave.log("app items=" .. tostring(r.items and #r.items) .. " home=" .. tostring(r.home) .. " tag=" .. tostring(r.tag) .. " perms=" .. table.concat(p, ","))
    for _, it in ipairs(r.items or {}) do weave.log("item " .. it.key .. " " .. it.kind .. " value=" .. tostring(it.value) .. " default=" .. tostring(it.default)) end
  end,
  function() res("set perm", set:app_set("t_settings", "連網路", "先問我")) end,
  function() res("set text", set:app_set("t_settings", "title", "一二三四五六七")) end,
  function() res("set text ok", set:app_set("t_settings", "title", "一二三")) end,
  function() res("open", set:open("t_settings")) end,
  function() res("set side", set:set("side", "打開通知")) end,                     -- 側上鍵已不是設定項：要被拒絕
  function()
    local keys = {}
    for _, it in ipairs(set:system().items or {}) do keys[#keys + 1] = it.key end
    weave.log("system keys " .. table.concat(keys, ","))
  end,
  function() res("set sync", set:set("sync", "每小時")) end,                         -- 同步頻率：即時／每 15 分鐘／每小時
  function() res("set sync live", set:set("sync", "即時")) end,
}
if touch then
  touch:on("event", function(t)
    if t.kind ~= "tap" then return end
    local f = rows[t.y // 100 + 1]
    if f then f(t.x) end
  end)
end
