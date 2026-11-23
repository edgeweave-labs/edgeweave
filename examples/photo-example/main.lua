-- photo-example: every interval_minutes, put the next picture of photo.library on every screen that accepts images.
--
-- What it shows:
--   * Palette conversion: photo.library.next gets the screen's width, height, palette and measured panel colours
--     (spec.panel_rgb) and answers an image already dithered to that palette. The app never touches pixels.
--   * Slow refresh: a six-colour e-paper panel takes many seconds to redraw, so the app changes the picture rarely
--     (interval_minutes) and tells the node when to come back (the next_wake_seconds argument of show).
--   * No redraw when nothing changed: when the library hands out the picture the screen already shows (a folder
--     with one picture), the app does not send a scene at all. (The node also compares a new frame with the one on
--     the panel and skips the refresh when they are identical; this is the app-side half of the same idea.)
-- Sizes, palette and colours come from .spec; there is no board name and no pixel number in this file.
local weave = require "weave"
local screens = weave.need("screen")
local photos = weave.need("photos")

local minutes = tonumber(weave.settings.interval_minutes) or 60
if minutes <= 0 then minutes = 60 end
local interval = math.floor(minutes * 60)

local current = {}                 -- node name -> name of the picture on its screen

local function background(spec)
  for _, c in ipairs(spec.palette) do
    if c == "white" then return c end
  end
  return spec.palette[1]
end

local function change(s)
  local spec = s.spec
  if not spec.max_image_bytes then
    weave.log("screen " .. s.node .. " does not accept images (no spec.max_image_bytes), skipped")
    return
  end
  local r = photos:next(spec.width, spec.height, spec.palette, spec.panel_rgb, "cover", "photo")
  if not r.ok then
    weave.log("no photo: " .. tostring(r.error))
    return
  end
  if current[s.node] == r.name then
    weave.log("same picture as before (" .. r.name .. "), nothing to redraw")
    return
  end
  if #r.bits > spec.max_image_bytes then
    weave.log("picture " .. r.name .. " is " .. #r.bits .. " bytes, more than max_image_bytes " .. spec.max_image_bytes)
    return
  end
  local scene = { background = background(spec),
                  elements = { { kind = "image", x = 0, y = 0, w = r.w, h = r.h, bpp = r.bpp, bits = r.bits } } }
  local res = s:show(scene, interval)          -- the second argument: "I will be back in this many seconds"
  if not res.ok then
    weave.log("screen " .. s.node .. " rejected the scene: " .. tostring(res.error))
    return
  end
  current[s.node] = r.name
  weave.log("showing " .. r.name .. " (" .. r.total .. " in the library)")
end

for _, s in ipairs(screens) do change(s) end
weave.every(interval, function()
  for _, s in ipairs(screens) do change(s) end
end)
