local weave = require "weave"
local screen, touch, apps = weave.need("screen"), weave.need("touch"), weave.need("apps")
local NODE = "pda"
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
weave.log("hubapps started online=" .. tostring(apps.online) .. " node=" .. tostring(apps.node) .. " id=" .. tostring(apps.id) .. " kind=" .. tostring(apps.kind))
apps:on_link(function(online) weave.log("hubapps link online=" .. tostring(online)) end)

local function show(what, r)
  local first = r.apps and r.apps[1] and r.apps[1].id or ""
  local store = r.installed and r.installed.store or ""
  weave.log(what .. " ok=" .. tostring(r.ok) .. " code=" .. tostring(r.code) .. " error=" .. tostring(r.error) .. " n=" .. tostring(r.apps and #r.apps or "-")
    .. " first=" .. first .. " store=" .. store .. " fallback=" .. tostring(r.installed and r.installed.fallback))
end

touch:on("event", function(t)
  if t.kind ~= "tap" then return end
  if t.y < 150 then
    show("catalog", apps:catalog(NODE))
  elseif t.y < 300 then
    show("install-sd", apps:install(NODE, "notes", nil, "sd"))
  elseif t.y < 450 then
    show("install-internal", apps:install(NODE, "notes", nil, "internal"))
  elseif t.y < 600 then
    show("remove", apps:remove(NODE, "notes"))
  else
    show("installed", apps:installed(NODE))
  end
end)
