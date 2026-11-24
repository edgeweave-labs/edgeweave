-- 簡報: a short list from the network, on the Metalio PDA.
-- Shows: the system status bar and title row (ui.chrome), two soft keys (sys.softkeys), a list built with weave.ui, net.http, weave.store, declared settings,
-- a notification (sys.notify), the minute event (sys.clock) and a home widget (ui.widget).
local weave = require "weave"
local UI = weave.ui

local ui = UI.new(weave.need("screen"), weave.need("text"))
local chrome, softkeys, touch = weave.need("chrome"), weave.need("softkeys"), weave.need("touch")
local clock, app, http = weave.need("clock"), weave.need("app"), weave.need("http")
local notify, widget = weave.need("notify"), weave.need("widget")

local ROW_H = 76
local STALE_S = 900                          -- matches [refresh] min_seconds: older than this, a refresh is due when the app comes to the front

-- The state is small: lines, which ones are done, when we fetched. It lives in weave.store so a restart (the device stops the app whenever another comes) loses nothing.
local state = weave.store.get("brief") or { lines = {}, done = {}, at = 0 }
local page, busy, status_line = 1, false, nil

local function now_epoch()
  local c = clock:now()
  return (c.ok and c.source ~= "none") and c.epoch or nil
end

local function save() weave.store.set("brief", state) end

local function age_text()
  local n = now_epoch()
  if not n or state.at == 0 then return nil end
  local m = (n - state.at) // 60
  return m < 1 and "剛剛更新" or (m < 60 and (m .. " 分鐘前") or ((m // 60) .. " 小時前"))
end

local function unread()
  local n = 0
  for i = 1, #state.lines do if not state.done[tostring(i)] then n = n + 1 end end
  return n
end

-- ---- the home widget: a snapshot of the unread count, drawn in the card's own coordinates (0,0 is its top left corner)
local function publish()
  ui.els = {}
  ui:text(14, 10, "簡報", 16)
  ui:text(14, 32, unread() .. " 則未讀", 28)
  local first = state.lines[1]
  if first then ui:text(14, 76, first, 16, { max_width = 186 }) end
  local r = widget:publish("small", { background = "white", elements = ui:take() })
  if not r.ok then weave.log("widget: " .. tostring(r.error)) end
end

-- ---- the page: everything below the system's title row (rect.y) and above the soft key strip (rect.y + rect.h)
local function per_page(rect) return math.max(1, (rect.h - 60) // ROW_H) end

local function draw()
  ui:redraw(function()
    local rect = chrome:get().rect
    local n = per_page(rect)
    local pages = math.max(1, (#state.lines + n - 1) // n)
    page = math.min(page, pages)
    ui:clear_hotspots()
    ui.els = {}
    local y = rect.y + 8
    if #state.lines == 0 then
      ui:empty(rect, busy and "更新中" or "沒有內容")
    else
      local first = (page - 1) * n + 1
      for i = first, math.min(#state.lines, first + n - 1) do
        local done = state.done[tostring(i)]
        ui:row(20, y, 440, state.lines[i], done and "已讀" or nil, { id = i, chevron = false, fn = function()
          state.done[tostring(i)] = not done or nil
          save()
          publish()
          draw()
        end })
        y = y + ROW_H
      end
    end
    local age = age_text()
    if age then ui:text(20, rect.y + rect.h - 40, age, 16) end
    ui:page_mark(page, pages, 460, rect.y + rect.h - 40)
    ui:flush()
  end)
end

-- ---- fetching
local function refresh()
  if busy then return end
  busy = true
  draw()
  local r = http:get(weave.settings.url, 10, 8192)           -- waits until the system's next sync window sends it
  busy = false
  if r.ok and r.status == 200 then
    local lines = {}
    for line in r.body:gmatch("[^\n]+") do
      lines[#lines + 1] = line
      if #lines >= weave.settings.items then break end
    end
    local known = {}
    for _, l in ipairs(state.lines) do known[l] = true end
    local fresh = 0
    for _, l in ipairs(lines) do if not known[l] then fresh = fresh + 1 end end
    state.lines, state.done, state.at = lines, {}, now_epoch() or 0
    save()
    if fresh > 0 and weave.settings.notify then
      notify:clear()                                          -- only our own notifications; one at a time is enough
      notify:post("info", "簡報有 " .. fresh .. " 則新內容", lines[1])
    end
    publish()
  else
    weave.log("refresh failed: " .. tostring(r.error or r.status))   -- keep showing what we have
  end
  draw()
end

-- ---- keys and touch
-- Soft keys: key 2 refreshes, key 3 marks everything read. Paging is by vertical swipe (keys 2 and 3 are ours now).
UI.softkeys(softkeys, {
  [2] = { "更新", function(code) if code == "click" then refresh() end end },
  [3] = { "全部已讀", function(code)
    if code ~= "click" then return end
    for i = 1, #state.lines do state.done[tostring(i)] = true end
    save()
    publish()
    draw()
  end },
})

ui:on_touch(touch, {
  swipe = function(dir)
    local rect = chrome:get().rect
    local n = per_page(rect)
    local pages = math.max(1, (#state.lines + n - 1) // n)
    if dir == "up" and page < pages then page = page + 1 draw()
    elseif dir == "down" and page > 1 then page = page - 1 draw() end
  end,
})

-- The minute event replaces weave.every(60, ...): only the age text changes, and the status bar redraws by itself.
clock:on("minute", function() draw() end)

app:on("foreground", function()
  local n = now_epoch()
  if state.at == 0 or (n and n - state.at > STALE_S) then refresh() end
end)
app:on("background", function() save() end)       -- the system stops the app after this turn

draw()
publish()
