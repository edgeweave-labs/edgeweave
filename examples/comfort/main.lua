-- Indoor comfort: every screen shows temperature and humidity in turn; any button turns the page.
-- Written against capabilities only: the size, colors and font sizes of a screen are read from .spec and the layout library does the arrangement.
-- The Chinese titles are on purpose: they show how a title is turned into a mask by raster.text (the app falls back to English without it).
local weave = require "weave"

local screens = weave.need("screen")
local temp = weave.need("temp")
local humidity = weave.need("humidity")     -- optional: nil when there is none
local buttons = weave.need("buttons")       -- optional
local text = weave.need("text")             -- optional

local PAGES = {
  { key = "temp",     zh = "室內", en = "Indoor",   unit = "C" },
  { key = "humidity", zh = "濕度", en = "Humidity", unit = "%RH" },
}

local state = { page = 1, temp = nil, humidity = nil }
local mask_cache = {}

-- The mask of a Chinese title (asked from raster.text at the size this screen suggests; nil without raster.text)
local function title_mask(spec, zh)
  if not text then return nil end
  local want = weave.layout.title_size(spec)
  local key = zh .. ":" .. want.px .. ":" .. want.max_width
  if mask_cache[key] == nil then
    local r = text:render(zh, want.px, want.max_width)
    if r.ok then
      mask_cache[key] = r
    else
      weave.log("raster.text failed, using the English title:", r.error)
      mask_cache[key] = false
    end
  end
  return mask_cache[key] or nil
end

local function scene_for(spec)
  local page = PAGES[state.page]
  return weave.layout.big_number(spec, {
    title = page.en,
    title_mask = title_mask(spec, page.zh),
    value = state[page.key],
    unit = page.unit,
    footer = state.page .. "/" .. #PAGES,
  })
end

-- Redraw every screen. A new event that arrives while drawing does not overlap: the drawing is repeated once it ends.
local drawing, again = false, false
local function render()
  if drawing then again = true return end
  drawing = true
  repeat
    again = false
    for _, s in ipairs(screens) do
      local res = s:show(scene_for(s.spec))
      if not res.ok then
        weave.log("screen " .. s.node .. " refused the scene:", res.error)
      end
    end
  until not again
  drawing = false
end

temp:on("value", function(v) state.temp = v render() end)
if humidity then humidity:on("value", function(v) state.humidity = v render() end) end
if buttons then
  for _, b in ipairs(buttons) do
    b:on("event", function(ev)
      if ev == "click" then
        state.page = state.page % #PAGES + 1
        render()
      end
    end)
  end
end

render()    -- draw once now (shows -- while there is no value yet)
