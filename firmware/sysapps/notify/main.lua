-- 通知中心（骨架）：「需要決定」（黑底的框）、「提醒」、「其他」。這一波只有清單、未讀點與「全部看過了」；
-- 按鍵：右＝下一頁、中＝上一頁；左鍵回首頁（系統攔截）、左鍵長按就是打開這一頁。
local weave = require "weave"
local sysui = require "sysui"
local L = weave.layout

local ui = sysui.new(weave.need("screen"), weave.need("text"))
local notify = weave.need("notify")
local status = weave.need("status")
local clock = weave.need("clock")
local touch = weave.need("touch")
local nextk, prevk = weave.need("next"), weave.need("prev")

local LEFT = 20
local ROW_H = 74
local BODY_TOP, BODY_BOTTOM = 116, 740

local items = {}
local pager = L.pager({ total = 0, per_page = 1 })
local regions = {}

local SECTIONS = {
  { kind = "decide", title = "需要決定" },
  { kind = "remind", title = "提醒" },
  { kind = "other", title = "其他" },
}

-- 把清單攤成一列一列（標題列、項目列），再依高度分頁
local function build_rows()
  local rows = {}
  for _, sec in ipairs(SECTIONS) do
    local mine = {}
    for _, it in ipairs(items) do
      local k = (it.kind == "decide" or it.kind == "remind") and it.kind or "other"
      if k == sec.kind then mine[#mine + 1] = it end
    end
    if #mine > 0 then
      rows[#rows + 1] = { head = sec.title .. (sec.kind == "decide" and ("（" .. #mine .. "）") or ""), h = 34 }
      for _, it in ipairs(mine) do rows[#rows + 1] = { item = it, decide = sec.kind == "decide", h = ROW_H } end
    end
  end
  local pages, page, y = {}, nil, BODY_TOP
  for _, r in ipairs(rows) do
    if page == nil or y + r.h > BODY_BOTTOM then page = { rows = {} } pages[#pages + 1] = page y = BODY_TOP end
    page.rows[#page.rows + 1] = { row = r, y = y }
    y = y + r.h
  end
  return pages
end

local function stamp(at, tz)
  if not at or at <= 0 then return "" end
  local t = (at + tz * 60) % 86400
  return string.format("%d:%02d", t // 3600, (t % 3600) // 60)
end

local function draw_once()
  local r = notify:list()
  items = r.ok and r.items or {}
  local pages = build_rows()
  pager:set_total(math.max(1, #pages))
  local st = status and status:get() or {}
  local c = clock and clock:now() or nil
  local tz = c and c.tz_offset_min or 0

  regions = {}
  ui.els = {}
  ui:day_bar({ clock = clock, unread = r.ok and r.unread or 0, wifi = st.ok and st.wifi or nil, battery = st.ok and st.battery or nil })
  ui:draw_text(LEFT, 50, "通知", 28)
  local bw, bh, bx, by = 150, 44, ui.W - LEFT - 150, 46
  ui:rect(bx, by, bw, bh, { radius = 8 })
  ui:rect(bx + 1, by + 1, bw - 2, bh - 2, { radius = 7 })
  ui:draw_text(bx + bw // 2, by + 10, "全部看過了", 16, { center = true })
  regions[#regions + 1] = { x = bx, y = by, w = bw, h = bh, id = "read_all" }

  local page = pages[pager.page]
  if page == nil then
    ui:draw_text(LEFT, BODY_TOP + 20, "目前沒有通知", 28)
  else
    for _, pr in ipairs(page.rows) do
      local row, y = pr.row, pr.y
      if row.head then
        ui:draw_text(LEFT, y + 6, row.head, 16)
      else
        local it = row.item
        if row.decide then
          ui:rect(LEFT, y, ui.W - 2 * LEFT, ROW_H - 8, { filled = true, radius = 8 })
          local when = stamp(it.at, tz)
          if when ~= "" then
            ui:draw_text(LEFT + 14, y + 8, it.title, 16, { color = "white", max_width = ui.W - 2 * LEFT - 28 })
            ui:draw_text(LEFT + 14, y + 34, when, 16, { color = "white" })
          else
            ui:draw_text(LEFT + 14, y + (ROW_H - 8 - 16) // 2, it.title, 16, { color = "white", max_width = ui.W - 2 * LEFT - 28 })    -- 沒有時間：標題置中，不留空行
          end
        else
          if it.unread then ui:rect(LEFT, y + 14, 10, 10, { filled = true, radius = 5 }) end
          ui:draw_text(LEFT + 20, y + 6, it.title, 16, { max_width = ui.W - 2 * LEFT - 20 })
          local detail = it.detail ~= "" and it.detail or ""
          local when = stamp(it.at, tz)
          local line = when
          if detail ~= "" then line = (when ~= "" and (when .. " · ") or "") .. detail end
          if line ~= "" then ui:draw_text(LEFT + 20, y + 32, line, 16, { max_width = ui.W - 2 * LEFT - 20 }) end
          ui:rect(LEFT, y + ROW_H - 4, ui.W - 2 * LEFT, 1, { filled = true })
        end
      end
    end
  end
  local fy = ui.H - 30
  if pager:pages() > 1 then ui:draw_text(400, fy, pager.page .. " / " .. pager:pages() .. (pager.page < pager:pages() and " ›" or ""), 16, { center = true }) end
  if pager.page > 1 then ui:draw_text(240, fy, "‹ 上一頁", 16, { center = true }) end
  ui:flush()
end

local function draw() ui:redraw(draw_once) end
draw()
weave.every(60, draw)

local function turn(name, code)
  if pager:key(name, code) then draw() end
end
if nextk then nextk:on("event", function(e) turn("next", e) end) end
if prevk then prevk:on("event", function(e) turn("prev", e) end) end
if touch then
  touch:on("event", function(t)
    if t.kind ~= "tap" then return end
    local r = L.hit(regions, t.x, t.y)
    if r and r.id == "read_all" then
      notify:mark_read()
      draw()
    end
  end)
end
