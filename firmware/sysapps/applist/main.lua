-- 全部 App：3 欄的方塊（圖示、名字；SD、遠端的 App 右上角有標記）。點一下開啟，長按一個 App 看它的設定。
-- 按鍵：右＝下一頁、中＝上一頁（第一頁再按就回首頁；長按＝第一頁）；左鍵（回首頁）由系統攔截。
local weave = require "weave"
local sysui = require "sysui"
local L = weave.layout

local ui = sysui.new(weave.need("screen"), weave.need("text"))
local apps = weave.need("apps")
local notify = weave.need("notify")
local settings = weave.need("settings")
local status = weave.need("status")
local clock = weave.need("clock")
local touch = weave.need("touch")
local nextk, prevk = weave.need("next"), weave.need("prev")

local COLS, TILE_H, GAP, LEFT, TOP, BOTTOM = 3, 120, 12, 20, 100, 764
local TILE_W = (ui.W - 2 * LEFT - (COLS - 1) * GAP) // COLS
local ROWS = (BOTTOM - TOP + GAP) // (TILE_H + GAP)
local LONG_S = 0.6

local list = {}
local pager = L.pager({ total = 0, per_page = COLS * ROWS })
local regions = {}
local note

local function launch(id)
  local res = apps:launch(id)
  if not res.ok then weave.log("開不了 " .. tostring(id) .. "：" .. tostring(res.error)) end
end

-- 長按一個 App 看它的設定：App 設定頁由設定 app 統一畫（sys.settings.open 打開設定 app、直接停在這個 App 的那一頁）。
-- 沒有設定 app、或這個項目沒有設定頁（例如遠端畫面）時，在標題列旁說一聲。
local function open_app_settings(app)
  local r = settings and settings:open(app.id)
  if not (r and r.ok) then note = "「" .. app.name .. "」沒有設定頁" end
end

local function draw_once()
  local r = apps:list()
  list = r.ok and r.apps or {}
  pager.per_page = COLS * ROWS
  pager:set_total(#list)
  local st = status and status:get() or {}
  local unread = nil
  if notify then
    local c = notify:count()
    unread = c.ok and c.unread or 0
  end
  regions = {}
  ui.els = {}
  local bell = ui:day_bar({ clock = clock, unread = unread, wifi = st.ok and st.wifi or nil, battery = st.ok and st.battery or nil })
  if bell then regions[#regions + 1] = { x = bell.x, y = bell.y, w = bell.w, h = bell.h, id = "bell", z = 5 } end
  ui:draw_text(LEFT, 50, "全部 App", 28)
  if note then
    ui:draw_text(0, 58, note, 16, { right = ui.W - LEFT })
  else
    ui:draw_text(0, 58, "長按一個 App 看它的設定", 16, { right = ui.W - LEFT })
  end
  local first, last = pager:range()
  for i = first, last do
    local app = list[i]
    local k = i - first
    local col, row = k % COLS, k // COLS
    local x, y = LEFT + col * (TILE_W + GAP), TOP + row * (TILE_H + GAP)
    ui:rect(x, y, TILE_W, TILE_H, { radius = 8 })
    ui:rect(x + 1, y + 1, TILE_W - 2, TILE_H - 2, { radius = 7 })
    local sx, sy = x + (TILE_W - 44) // 2, y + 16
    ui:rect(sx, sy, 44, 44, { filled = true, radius = 8 })
    local mm = ui:mask(app.mark, 28)
    ui:draw_text(x + TILE_W // 2, sy + (44 - (mm and mm.h or 28)) // 2, app.mark, 28, { center = true, color = "white" })
    ui:draw_text(x + TILE_W // 2, y + 76, app.name, 16, { center = true, max_width = TILE_W - 8 })
    if app.tag ~= "" then
      local tm = ui:mask(app.tag, 16)
      if tm then
        local tw = tm.w + 10
        ui:rect(x + TILE_W - tw - 6, y + 6, tw, tm.h + 4, { radius = 4 })
        ui:draw_text(x + TILE_W - tw - 1, y + 8, app.tag, 16)
      end
    end
    regions[#regions + 1] = { x = x, y = y, w = TILE_W, h = TILE_H, id = app.id, app = app, z = 1 }
  end
  if #list == 0 then ui:draw_text(LEFT, TOP + 8, "還沒有可以開的 App", 16) end
  local fy = ui.H - 30
  ui:draw_text(240, fy, pager.page == 1 and "‹ 首頁" or "‹ 上一頁", 16, { center = true })
  ui:draw_text(400, fy, pager.page .. " / " .. pager:pages() .. (pager.page < pager:pages() and " ›" or ""), 16, { center = true })
  regions[#regions + 1] = { x = 160, y = ui.H - 40, w = 160, h = 40, id = "~prev", z = 2 }
  regions[#regions + 1] = { x = 320, y = ui.H - 40, w = 160, h = 40, id = "~next", z = 2 }
  ui:flush()
end

local function draw() ui:redraw(draw_once) end

local function go(name, code)
  local changed, edge = pager:key(name, code)
  note = nil
  if changed then draw() elseif edge == "first" then launch("home") end
end

draw()
weave.every(60, draw)

if nextk then nextk:on("event", function(e) go("next", e) end) end
if prevk then prevk:on("event", function(e) go("prev", e) end) end

local down
if touch then
  touch:on("event", function(t)
    if t.kind == "down" then
      down = { x = t.x, y = t.y, at = weave.now(), moved = false }
    elseif t.kind == "move" then
      if down and (math.abs(t.x - down.x) > 24 or math.abs(t.y - down.y) > 24) then down.moved = true end
    elseif t.kind == "up" then
      local d = down
      down = nil
      if d and not d.moved and weave.now() - d.at >= LONG_S then
        local r = L.hit(regions, d.x, d.y)
        if r and r.app then open_app_settings(r.app) draw() end
      end
    elseif t.kind == "tap" then
      local r = L.hit(regions, t.x, t.y)
      if not r then return end
      if r.id == "bell" then launch("notify")
      elseif r.id == "~prev" then go("prev", "click")
      elseif r.id == "~next" then go("next", "click")
      else launch(r.id) end
    end
  end)
end
