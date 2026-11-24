-- 首頁：三片面板「通知｜首頁｜App」排成一排（固定順序、不繞圈），開機和左鍵都停在中間的「首頁」。
--   首頁＝小工具（各個 App 發布的最後一張快照），右上角「設定」；通知＝通知清單，標題列有「全部看過了」；App＝全部 App 的方塊，長按一個 App 看它的設定。
-- 換片：點標題、點狀態列的鈴鐺（跳到通知）、橫向滑動（系統層判斷：至少 100 px、水平壓過垂直 2 倍，往左滑＝換到右邊那片）。
-- 一片放不下：直向滑動，或中鍵（上一頁）與右鍵（下一頁）翻頁；右鍵在這一片的最後一頁就換到下一片，中鍵在第一頁就換到上一片。
-- 為什麼是同一個 app：換片只換畫面，不重開 Lua。三片的資料（小工具、App 清單、通知）開機時一次讀好放在記憶體，每一頁畫好的元素也留著（資料沒變就直接用），
-- 換片＝把已經畫好的那一頁交給螢幕，一次局部刷新；資料每分鐘、連線翻轉、全部看過了才重讀。左鍵（回首頁）由系統攔截。
local weave = require "weave"
local sysui = require "sysui"
local L = weave.layout

local ui = sysui.new(weave.need("screen"), weave.need("text"), { cache = 260 })
local apps = weave.need("apps")
local widget = weave.need("widget")
local notify = weave.need("notify")
local settings = weave.need("settings")
local status = weave.need("status")
local clock = weave.need("clock")
local touch = weave.need("touch")
local nextk, prevk = weave.need("next"), weave.need("prev")

local W, H = ui.W, ui.H
local LEFT, BOTTOM = 20, 748
local HEAD_Y = 54                             -- 標題列的頂端：離狀態列的粗線（y＝36–38）至少 16 px，三片一樣
local TOP = 112                               -- 通知、App 的內容頂端（標題列與按鈕到 y＝100）
local DATE_Y, TOP_HOME = 106, 158             -- 首頁：日期一行（28 px）在標題列下面，小工具從 158 開始
local ELEM_BUDGET = 88                            -- 一頁小工具最多放幾個元素（整張場景上限 128，標題列與頁點占二十幾個）
local LONG_S = 0.6
local DOT_Y = 774
local PANELS = { "notify", "home", "apps" }
local TITLES = { notify = "通知", home = "首頁", apps = "App" }
-- 標題列右邊的按鈕（畫出來的框；點擊範圍再放大一點，手指好按）
local SET_BTN = { x = 364, y = 52, w = 96, h = 48 }
local READ_BTN = { x = W - LEFT - 150, y = 54, w = 150, h = 44 }
local COLS, TILE_H, GAP = 3, 120, 12
local TILE_W = (W - 2 * LEFT - (COLS - 1) * GAP) // COLS
local ROWS = (BOTTOM - TOP + GAP) // (TILE_H + GAP)
local ROW_H = 74

local cur = 2                                     -- 目前是第幾片（PANELS 的索引）
do
  local want = weave.settings and weave.settings.panel
  if want == "notify" then cur = 1 end
end
local page = { 1, 1, 1 }                          -- 每一片目前在第幾頁

local snap = { st = {}, now = nil, tz = 0, unread = 0, widgets = {}, applist = {}, items = {} }
local layout = {}                                 -- layout[片] = { n = 頁數, ... }：資料變了才重排
local frames = {}                                 -- frames[片][頁] = { els =, regions = }：畫好的一頁，資料變了才清掉
local regions = {}                                -- 現在螢幕上的點擊區

local function launch(id)
  local res = apps:launch(id)
  if not res.ok then weave.log("開不了 " .. tostring(id) .. "：" .. tostring(res.error)) end
end

-- ---------------------------------------------------------------- 資料（開機、每分鐘、連線翻轉、全部看過了才讀）

local function load_data()
  snap.st = status and status:get() or {}
  local c = clock and clock:now() or nil
  snap.now = (c and c.ok and c.source ~= "none") and c.epoch or nil
  snap.tz = c and c.tz_offset_min or 0
  snap.widgets = sysui.load_widgets(widget)
  local r = apps:list()
  snap.applist = r.ok and r.apps or {}
  local n = notify:list()
  snap.items = n.ok and n.items or {}
  snap.unread = n.ok and n.unread or 0
end

-- 通知清單攤成一列一列（標題列、項目列），再依高度分頁
local SECTIONS = { { kind = "decide", title = "需要決定" }, { kind = "remind", title = "提醒" }, { kind = "other", title = "其他" } }
local function notify_pages()
  local rows = {}
  for _, sec in ipairs(SECTIONS) do
    local mine = {}
    for _, it in ipairs(snap.items) do
      local k = (it.kind == "decide" or it.kind == "remind") and it.kind or "other"
      if k == sec.kind then mine[#mine + 1] = it end
    end
    if #mine > 0 then
      rows[#rows + 1] = { head = sec.title .. (sec.kind == "decide" and ("（" .. #mine .. "）") or ""), h = 34 }
      for _, it in ipairs(mine) do rows[#rows + 1] = { item = it, decide = sec.kind == "decide", h = ROW_H } end
    end
  end
  local pages, pg, y = {}, nil, TOP
  for _, r in ipairs(rows) do
    if pg == nil or y + r.h > BOTTOM then pg = { rows = {} } pages[#pages + 1] = pg y = TOP end
    pg.rows[#pg.rows + 1] = { row = r, y = y }
    y = y + r.h
  end
  return pages
end

local function relayout()
  layout = {
    home = sysui.pack_cells(snap.widgets, LEFT, TOP_HOME, BOTTOM, ELEM_BUDGET),
    notify = notify_pages(),
    apps = {},
  }
  local per = COLS * ROWS
  for i = 1, math.max(1, (#snap.applist + per - 1) // per) do layout.apps[i] = { first = (i - 1) * per + 1, last = math.min(#snap.applist, i * per) } end
  if #layout.home == 0 then layout.home[1] = { cells = {} } end
  if #layout.notify == 0 then layout.notify[1] = { rows = {} } end
  for i, name in ipairs(PANELS) do page[i] = math.max(1, math.min(page[i], #layout[name])) end
  frames = {}
end

local function reload()
  load_data()
  relayout()
end

-- ---------------------------------------------------------------- 畫一頁（回傳 { els =, regions = }；畫好的留在 frames，換片時直接用）

local function stamp(at, tz)
  if not at or at <= 0 then return "" end
  local t = (at + tz * 60) % 86400
  return string.format("%d:%02d", t // 3600, (t % 3600) // 60)
end

local function paint_notify(pg)
  for _, pr in ipairs(pg.rows) do
    local row, y = pr.row, pr.y
    if row.head then
      ui:draw_text(LEFT, y + 6, row.head, 16)
    else
      local it = row.item
      if row.decide then
        ui:rect(LEFT, y, W - 2 * LEFT, ROW_H - 8, { filled = true, radius = 8 })
        local when = stamp(it.at, snap.tz)
        if when ~= "" then
          ui:draw_text(LEFT + 14, y + 8, it.title, 16, { color = "white", max_width = W - 2 * LEFT - 28 })
          ui:draw_text(LEFT + 14, y + 34, when, 16, { color = "white" })
        else
          ui:draw_text(LEFT + 14, y + (ROW_H - 8 - 16) // 2, it.title, 16, { color = "white", max_width = W - 2 * LEFT - 28 })
        end
      else
        if it.unread then ui:rect(LEFT, y + 14, 10, 10, { filled = true, radius = 5 }) end
        ui:draw_text(LEFT + 20, y + 6, it.title, 16, { max_width = W - 2 * LEFT - 20 })
        local when = stamp(it.at, snap.tz)
        local line = when
        if it.detail and it.detail ~= "" then line = (when ~= "" and (when .. " · ") or "") .. it.detail end
        if line ~= "" then ui:draw_text(LEFT + 20, y + 32, line, 16, { max_width = W - 2 * LEFT - 20 }) end
        ui:rect(LEFT, y + ROW_H - 4, W - 2 * LEFT, 1, { filled = true })
      end
    end
  end
  if #snap.items == 0 then ui:draw_text(LEFT, TOP + 20, "目前沒有通知", 28) end
end

local function paint_home(pg)
  if #pg.cells == 0 then
    ui:rect(LEFT, TOP_HOME, W - 2 * LEFT, 72, { radius = 8 })
    ui:draw_text(LEFT + 16, TOP_HOME + 20, "還沒有小工具", 28)
    return
  end
  for _, cell in ipairs(pg.cells) do
    local e = cell.entry
    ui:draw_cell(cell, { remote_off = e.remote and not snap.st.hub, stamp = sysui.stamp_text(e, snap.now, snap.tz, snap.st.hub) })
    regions[#regions + 1] = { x = cell.x, y = cell.y, w = cell.w, h = cell.h, id = "w:" .. e.app, z = 1 }
  end
end

local function paint_apps(pg)
  for i = pg.first, pg.last do
    local app = snap.applist[i]
    local k = i - pg.first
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
  if #snap.applist == 0 then ui:draw_text(LEFT, TOP + 8, "還沒有可以開的 App", 16) end
end

local function paint(pi, pn)
  local name = PANELS[pi]
  local pg = layout[name][pn]
  regions = {}
  ui.els = {}
  local st = snap.st
  local bell = ui:day_bar({ clock = clock, unread = snap.unread, wifi = st.ok and st.wifi or nil, battery = st.ok and st.battery or nil })
  if bell then regions[#regions + 1] = { x = bell.x, y = bell.y, w = bell.w, h = bell.h, id = "go:1", z = 5 } end
  -- 標題列：通知　首頁　App（現在這個又粗又大），點一下跳過去
  local tr = ui:pivot_header({ TITLES.notify, TITLES.home, TITLES.apps }, pi, LEFT, HEAD_Y)
  for i, r in ipairs(tr) do regions[#regions + 1] = { x = r.x, y = r.y, w = r.w, h = r.h, id = "go:" .. i, z = 5 } end
  if name == "home" then
    local date = sysui.date_text(clock)
    if date then ui:draw_text(LEFT, DATE_Y, date, 28) end
    ui:rect(SET_BTN.x, SET_BTN.y, SET_BTN.w, SET_BTN.h, { radius = 8 })
    local gw = ui:icon("gear", SET_BTN.x + 16, SET_BTN.y + (SET_BTN.h - 16) // 2, "black")
    local lm = ui:mask("設定", 20)
    ui:draw_text(SET_BTN.x + 16 + gw + 8, SET_BTN.y + (SET_BTN.h - (lm and lm.h or 20)) // 2, "設定", 20)
    regions[#regions + 1] = { x = SET_BTN.x - 8, y = SET_BTN.y - 4, w = SET_BTN.w + 16, h = SET_BTN.h + 4, id = "settings", z = 5 }
    paint_home(pg)
  elseif name == "notify" then
    ui:rect(READ_BTN.x, READ_BTN.y, READ_BTN.w, READ_BTN.h, { radius = 8 })
    ui:rect(READ_BTN.x + 1, READ_BTN.y + 1, READ_BTN.w - 2, READ_BTN.h - 2, { radius = 7 })
    ui:draw_text(READ_BTN.x + READ_BTN.w // 2, READ_BTN.y + 12, "全部看過了", 16, { center = true })
    regions[#regions + 1] = { x = READ_BTN.x, y = READ_BTN.y, w = READ_BTN.w, h = READ_BTN.h, id = "read_all", z = 5 }
    paint_notify(pg)
  else
    paint_apps(pg)
  end
  -- 最下面：頁點（現在在哪一片），一片放不下時右邊印頁碼
  ui:dots(#PANELS, pi, W // 2, DOT_Y)
  local pages = #layout[name]
  if pages > 1 then ui:draw_text(0, DOT_Y - 8, pn .. " / " .. pages, 16, { right = W - LEFT }) end
  return { els = ui:take(), regions = regions }
end

-- 把現在這一片這一頁交給螢幕：畫好的直接用；沒畫過才畫
local function show_current(why)
  ui:redraw(function()
    local fr = frames[cur] and frames[cur][page[cur]]
    local cached = fr ~= nil
    if not fr then
      fr = paint(cur, page[cur])
      frames[cur] = frames[cur] or {}
      frames[cur][page[cur]] = fr
    end
    regions = fr.regions
    ui.els = fr.els
    ui:flush()
    weave.log(string.format("pivot %s panel=%s page=%d/%d cached=%d", why or "show", PANELS[cur], page[cur], #layout[PANELS[cur]], cached and 1 or 0))
  end)
end

-- ---------------------------------------------------------------- 換片、翻頁

local function enter(i, from)
  if i < 1 or i > #PANELS or i == cur then return end
  cur = i
  page[i] = from == "last" and #layout[PANELS[i]] or 1
  show_current("switch")
end

local function turn(delta)
  local n = #layout[PANELS[cur]]
  local p = math.max(1, math.min(n, page[cur] + delta))
  if p == page[cur] then return false end
  page[cur] = p
  show_current("page")
  return true
end

reload()
show_current("start")

-- 資料每分鐘重讀一次（時間、電量、各 App 的新快照）；連線狀態一翻轉就立刻重讀。在首頁第一頁時順便重開首頁，讓系統先把「本機」之類只在這裡更新的快照更新一輪
-- （換頁看到一半、在別片時不打斷）；系統隔 20 秒內不會重跑第二輪，畫面沒變時節點不會刷新面板。
local function refresh()
  if cur == 2 and page[2] == 1 and #layout.home <= 1 then launch("home") return end
  reload()
  show_current("refresh")
end
weave.every(60, refresh)
if status then status:on("changed", function() refresh() end) end

-- ---------------------------------------------------------------- 按鍵：中鍵上一頁、右鍵下一頁；一片的邊緣就換片（不繞圈）

if nextk then nextk:on("event", function(e)
  if e ~= "click" then return end
  if not turn(1) then enter(cur + 1, "first") end
end) end
if prevk then prevk:on("event", function(e)
  if e ~= "click" then return end
  if not turn(-1) then enter(cur - 1, "last") end
end) end

-- ---------------------------------------------------------------- 觸控

local down
local function open_app_settings(app)
  if settings then settings:open(app.id) end
end

if touch then
-- 橫向、直向滑動由系統層判斷（touch 的 swipe 資料點）；沒有這個資料點的節點（例如 Hub 上別台的觸控）訂閱不了，照樣靠標題和按鍵換片
pcall(function()
  touch:on("swipe", function(s)
    down = nil
    if s.dir == "left" then enter(cur + 1, "first")
    elseif s.dir == "right" then enter(cur - 1, "first")
    elseif s.dir == "up" then turn(1)
    elseif s.dir == "down" then turn(-1) end
  end)
end)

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
      if r == nil and cur == 2 then launch("homeedit")              -- 首頁的空白處長按：編輯首頁
      elseif r and r.app then open_app_settings(r.app) end          -- App 那一片：長按一個 App 看它的設定
    end
  elseif t.kind == "tap" then
    local r = L.hit(regions, t.x, t.y)
    if not r then return end
    if r.id:sub(1, 3) == "go:" then enter(tonumber(r.id:sub(4)), "first")
    elseif r.id == "settings" then launch("settings")
    elseif r.id == "read_all" then
      notify:mark_read()
      reload()
      show_current("read_all")
    elseif r.id:sub(1, 2) == "w:" then launch(r.id:sub(3))
    else launch(r.id) end
  end
end)
end
