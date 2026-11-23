-- Test app for the sleep cycle (not an example for users). Same rules as any app that serves sleeping screens:
--   * a screen whose node.sleep declares deep = true is driven by the node's "woke" event; others run on a timer;
--   * show(scene, next_wake_seconds) when the content changed, otherwise only hint(next_wake_seconds) so the node knows when to come back;
--   * after two rounds without a change the interval stretches from 900 to 1800 seconds.
local weave = require "weave"
local screens = weave.need("screen")
local sleeps = weave.need("sleep") or {}
local status = weave.need("status")

local base_interval, slow_interval, quiet_needed = 900, 1800, 2
local interval, quiet = base_interval, 0
local drawn = {}

local function sleep_cap_of(s)
  for _, c in ipairs(sleeps) do if c.node == s.node then return c end end
end

local function scene_for(spec, text)
  return { background = spec.palette[1], elements = { { kind = "text", x = 2, y = 2, text = text, tier = "small", color = spec.palette[2] } } }
end

local function cycle(which)
  local r = status:read()
  local text = r.cpu_pct and ("CPU " .. tostring(r.cpu_pct)) or "NO DATA"
  local changed = false
  for _, i in ipairs(which) do if drawn[i] ~= text then changed = true end end
  if changed then quiet, interval = 0, base_interval else
    quiet = quiet + 1
    if quiet >= quiet_needed then interval = slow_interval end
  end
  for _, i in ipairs(which) do
    local s = screens[i]
    if drawn[i] ~= text then
      local res = s:show(scene_for(s.spec, text), interval)
      if res.ok then drawn[i] = text else weave.log("screen " .. s.node .. " rejected the scene: " .. tostring(res.error)) end
    else
      local sl = sleep_cap_of(s)
      if sl then sl:hint(interval) end
    end
  end
end

local timer_screens, woke_screens = {}, {}
for i, s in ipairs(screens) do
  local c = sleep_cap_of(s)
  if c ~= nil and c.spec.deep == true then woke_screens[#woke_screens + 1] = i else timer_screens[#timer_screens + 1] = i end
end

for _, c in ipairs(sleeps) do
  if c.spec.deep == true then
    local mine = {}
    for _, i in ipairs(woke_screens) do if screens[i].node == c.node then mine[#mine + 1] = i end end
    if #mine > 0 then
      c:on("woke", function() local ok, err = pcall(cycle, mine) if not ok then weave.log("cycle failed: ", err) end end)
    end
  end
end

if #timer_screens > 0 then
  while true do
    local ok, err = pcall(cycle, timer_screens)
    if not ok then weave.log("cycle failed: ", err) end
    weave.sleep(interval)
  end
end
