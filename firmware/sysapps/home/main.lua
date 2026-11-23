-- 首頁（這一版：App 清單）：3 欄的方塊，點一下開啟；下一頁／上一頁鍵翻頁。左鍵（回首頁）由系統攔截，app 看不到。
local weave = require "weave"
local sysui = require "sysui"

local ui = sysui.new(weave.need("screen"), weave.need("text"))
local apps_cap = weave.need("apps")
local status = weave.need("status")
local clock = weave.need("clock")
local touch = weave.need("touch")
local nextk, prevk = weave.need("next"), weave.need("prev")

local COLS, TILE_H, GAP, TOP = 3, 120, 12, 120
local MARGIN = 21
local TILE_W = (ui.W - 2 * MARGIN - (COLS - 1) * GAP) // COLS
local ROWS = (ui.H - TOP - 50 + GAP) // (TILE_H + GAP)
local PER_PAGE = COLS * ROWS

local list = {}
local page = 1
local tiles = {}        -- 這一頁每個方塊的位置，點擊判定用

local function pages() return math.max(1, (#list + PER_PAGE - 1) // PER_PAGE) end

local function net_text()
  if not status then return "" end
  local s = status:get()
  if not s.ok then return "" end
  local conn = s.hub and "主機已連上" or "主機離線"
  if s.battery and s.battery >= 0 then return conn .. "　" .. s.battery .. "%" end
  return conn
end

local function draw_once()
  tiles = {}
  ui:status_bar(sysui.clock_text(clock), net_text())
  local y0 = TOP
  local nh = ui:notice(weave.settings.notice)
  ui:draw_text(20, 46 + nh, "全部 App", 28)
  ui:draw_text(0, 56 + nh, "點一下開啟", 16, { right = ui.W - 20 })
  y0 = TOP + nh
  local first = (page - 1) * PER_PAGE
  for i = 1, PER_PAGE do
    local app = list[first + i]
    if not app then break end
    local col, row = (i - 1) % COLS, (i - 1) // COLS
    local x, y = MARGIN + col * (TILE_W + GAP), y0 + row * (TILE_H + GAP)
    if y + TILE_H > ui.H - 40 then break end
    ui:rect(x, y, TILE_W, TILE_H, { radius = 8 })
    ui:rect(x + (TILE_W - 48) // 2, y + 12, 48, 48, { filled = true, radius = 8 })
    local mm = ui:mask(app.mark, 28)
    ui:draw_text(x + TILE_W // 2, y + 12 + (48 - (mm and mm.h or 28)) // 2, app.mark, 28, { center = true, color = "white" })
    ui:draw_text(x + TILE_W // 2, y + 80, app.name, 16, { center = true, max_width = TILE_W - 8 })
    if app.tag ~= "" then ui:draw_text(x + TILE_W - 6, y + 6, app.tag, 16, { right = x + TILE_W - 6 }) end
    tiles[#tiles + 1] = { x = x, y = y, w = TILE_W, h = TILE_H, id = app.id }
  end
  ui:draw_text(0, ui.H - 34, page .. " / " .. pages(), 16, { right = ui.W - 20 })
  ui:flush()
end

local function draw() ui:redraw(draw_once) end

local function turn(delta)
  local p = math.max(1, math.min(pages(), page + delta))
  if p ~= page then page = p draw() end
end

local r = apps_cap:list()
if r.ok then list = r.apps end
draw()
weave.every(60, draw)     -- 狀態列的時間：每分鐘重畫（畫面沒變時節點不刷新）

if nextk then nextk:on("event", function(e) if e == "click" then turn(1) end end) end
if prevk then prevk:on("event", function(e) if e == "click" then turn(-1) end end) end
if touch then
  touch:on("event", function(t)
    if t.kind ~= "tap" then return end
    for _, tile in ipairs(tiles) do
      if t.x >= tile.x and t.x < tile.x + tile.w and t.y >= tile.y and t.y < tile.y + tile.h then
        local res = apps_cap:launch(tile.id)
        if not res.ok then weave.log("開不了 " .. tile.id .. "：" .. tostring(res.error)) end
        return
      end
    end
  end)
end
