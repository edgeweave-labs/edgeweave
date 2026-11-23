-- photo-example: every interval_minutes, put the next picture of photo.library on every screen that accepts images.
--
-- What it shows:
--   * Palette conversion: photo.library.next gets the screen's width, height, palette and measured panel colours
--     (spec.panel_rgb) and answers an image already dithered to that palette. The app never touches pixels.
--   * Slow refresh: a six-colour e-paper panel takes many seconds to redraw, so the app changes the picture rarely
--     (interval_minutes) and tells the node when to come back (the second argument of show, and hint for sleeping nodes).
--     A screen whose node.sleep declares deep = true is asleep between rounds: it is driven by its "woke" event, and when it is
--     not time yet the app only answers with a hint, so the node goes back to sleep without touching the panel.
--   * No redraw when nothing changed: when the library hands out the picture the screen already shows (a folder
--     with one picture), the app does not send a scene at all. (The node also compares a new frame with the one on
--     the panel and skips the refresh when they are identical; this is the app-side half of the same idea.)
-- Sizes, palette and colours come from .spec; there is no board name and no pixel number in this file.
local weave = require "weave"
local screens = weave.need("screen")
local photos = weave.need("photos")
local sleeps = weave.need("sleep") or {}

local minutes = tonumber(weave.settings.interval_minutes) or 60
if minutes <= 0 then minutes = 60 end
local interval = math.floor(minutes * 60)

local current = {}                 -- node name -> name of the picture on its screen
local changed_at = {}              -- node name -> weave.now() of the last change (only for sleeping screens)

local function background(spec)
  for _, c in ipairs(spec.palette) do
    if c == "white" then return c end
  end
  return spec.palette[1]
end

local function sleep_cap_of(s)
  for _, c in ipairs(sleeps) do
    if c.node == s.node then return c end
  end
end

-- Show the next picture. Returns true when the screen was redrawn.
local function change(s)
  local spec = s.spec
  if not spec.max_image_bytes then
    weave.log("screen " .. s.node .. " does not accept images (no spec.max_image_bytes), skipped")
    return false
  end
  local r = photos:next(spec.width, spec.height, spec.palette, spec.panel_rgb, "cover", "photo")
  if not r.ok then
    weave.log("no photo: " .. tostring(r.error))
    return false
  end
  if current[s.node] == r.name then
    weave.log("same picture as before (" .. r.name .. "), nothing to redraw")
    return false
  end
  if #r.bits > spec.max_image_bytes then
    weave.log("picture " .. r.name .. " is " .. #r.bits .. " bytes, more than max_image_bytes " .. spec.max_image_bytes)
    return false
  end
  local scene = { background = background(spec),
                  elements = { { kind = "image", x = 0, y = 0, w = r.w, h = r.h, bpp = r.bpp, bits = r.bits } } }
  local res = s:show(scene, interval)          -- the second argument: "I will be back in this many seconds"
  if not res.ok then
    weave.log("screen " .. s.node .. " rejected the scene: " .. tostring(res.error))
    return false
  end
  current[s.node] = r.name
  weave.log("showing " .. r.name .. " (" .. r.total .. " in the library)")
  return true
end

local timer_screens = {}
for _, s in ipairs(screens) do
  local c = sleep_cap_of(s)
  if c ~= nil and c.spec.deep == true then
    -- asleep between rounds: answer every wake with either a new picture or a hint
    c:on("woke", function()
      local due = changed_at[s.node] == nil or (weave.now() - changed_at[s.node]) >= interval
      local wait = interval
      if due then
        if change(s) then changed_at[s.node] = weave.now() end
      else
        wait = math.max(60, math.floor(interval - (weave.now() - changed_at[s.node])))
      end
      if not due or not current[s.node] or changed_at[s.node] ~= weave.now() then
        local h = c:hint(wait)                  -- nothing was drawn: tell the node when to come back
        if not h.ok then weave.log("node " .. s.node .. " refused the sleep hint: " .. tostring(h.error)) end
      end
    end)
  else
    timer_screens[#timer_screens + 1] = s
  end
end

if #timer_screens > 0 then
  while true do
    for _, s in ipairs(timer_screens) do change(s) end
    weave.sleep(interval)
  end
end
