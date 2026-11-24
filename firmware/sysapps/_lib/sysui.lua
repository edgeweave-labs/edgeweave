-- sysui：系統 app 共用的小畫面工具（文字遮罩、狀態列、標題、分頁）。每個系統 app 建置時都會帶一份（runtime/embed_apps.py 的 _lib）。
-- 只用一般 app 也有的東西：weave.need 拿到的 display.scene 與 raster.text 能力，不碰任何只有裝置才有的 API。
-- 螢幕大小與色盤都從能力的 spec 讀；文字一律經 raster.text（含中文）點陣化成遮罩。
local weave = require "weave"
local U = {}
U.__index = U

-- o.cache：文字遮罩最多留幾筆（預設 80；超過整批清掉重來）。首頁有三片面板，要放得下三片的字，不然每次換片都重新點陣化。
function U.new(screen, text, o)
  local self = setmetatable({}, U)
  self.screen, self.text = screen, text
  self.W, self.H = screen.spec.width, screen.spec.height
  self.els = {}
  self.cache, self.cache_n = {}, 0
  self.cache_max = (o and o.cache) or 80
  return self
end

-- 文字遮罩（同一段文字不重複向 raster.text 要）
function U:mask(str, px, maxw)
  if not self.text or str == nil or str == "" then return nil end
  local key = px .. ":" .. (maxw or 0) .. ":" .. str
  local m = self.cache[key]
  if m == nil then
    local r = self.text:render(str, px, maxw or self.W)
    if r.ok and r.w > 0 and r.h > 0 then m = r else m = false end
    self.cache_n = self.cache_n + 1
    if self.cache_n > self.cache_max then self.cache, self.cache_n = {}, 0 end
    self.cache[key] = m
  end
  return m or nil
end

-- 畫文字，回傳寬、高。o.right＝靠右對齊的右緣 x；o.center＝以 x 為中心；o.color 預設黑；o.max_width 超過就換行。
function U:draw_text(x, y, str, px, o)
  o = o or {}
  local m = self:mask(str, px, o.max_width)
  if not m then return 0, 0 end
  local ex = x
  if o.right then ex = o.right - m.w elseif o.center then ex = x - m.w // 2 end
  self.els[#self.els + 1] = { kind = "mask", x = ex, y = y, w = m.w, h = m.h, color = o.color or "black", bits = m.bits }
  return m.w, m.h
end

function U:rect(x, y, w, h, o)
  o = o or {}
  self.els[#self.els + 1] = { kind = "rect", x = x, y = y, w = w, h = h, color = o.color or "black", filled = o.filled, radius = o.radius }
end

-- 狀態列左邊的時間（sys.clock）：「14:05」；沒有時鐘能力或還沒有可信的時間（source 是 none）就是空字串
function U.clock_text(clock)
  if not clock then return "" end
  local c = clock:now()
  if not c.ok or c.source == "none" then return "" end
  return string.format("%d:%02d", c.h, c.mi)
end

-- 同一時間只畫一張：畫的過程要等 raster.text 與其他能力回覆（讓出），這時另一個回呼（鍵、觸控、計時）進來也想畫，
-- 就會把元素混在同一份清單裡。忙的時候只記一筆「畫完再畫一次」。
function U:redraw(fn)
  if self.busy then self.again = true return end
  self.busy = true
  repeat
    self.again = false
    local ok, err = pcall(fn)
    if not ok then self.busy = false error(err, 0) end
  until not self.again
  self.busy = false
end

-- 頂端狀態列（高 36，下面一條粗線）：左邊 left、右邊 right
function U:status_bar(left, right)
  if left and left ~= "" then self:draw_text(16, 8, left, 16) end
  if right and right ~= "" then self:draw_text(0, 8, right, 16, { right = self.W - 16 }) end
  self:rect(0, 36, self.W, 2, { filled = true })
end

-- 停下來的說明：畫在狀態列下面的一個框，最多兩行；回傳佔掉的高度
function U:notice(str)
  if not str or str == "" then return 0 end
  local m = self:mask(str, 16, self.W - 56)
  if not m then return 0 end
  local h = m.h + 16
  self:rect(16, 46, self.W - 32, h, { radius = 6 })
  self:draw_text(28, 54, str, 16, { max_width = self.W - 56 })
  return h + 8
end

-- 取走目前畫好的元素（小工具快照用：畫在一個以小工具左上角為原點的場景片段，不上屏）
function U:take()
  local els = self.els
  self.els = {}
  return els
end

function U:flush()
  local r = self.screen:show({ background = "white", elements = self.els })
  self.els = {}
  if not r.ok then weave.log("畫面被拒絕：" .. tostring(r.error)) end
  return r
end

-- ================================================================ 首頁、全部 App、待機頁共用（T8）

-- 小圖示：用字串畫的 1 bpp 點陣（# 是黑點），轉成一個遮罩元素。同一個圖示不重複轉。
local ICONS = {
  bell = { "......####......", "....########....", "...##########...", "...##########...", "..############..", "..############..",
           "..############..", "..############..", ".##############.", ".##############.", "################", "................",
           "......####......", "......####......" },
  -- 向右的箭頭（待機頁滑桿的滑塊）、齒輪（首頁「設定」）
  chevron_right = { "##......", "###.....", ".###....", "..###...", "...###..", "....###.", ".....###", "......##",
                    "......##", ".....###", "....###.", "...###..", "..###...", ".###....", "###.....", "##......" },
  gear = { ".......##.......", "..##...##...##..", ".####.####.####.", "..############..", "...####..####...", ".#####....#####.",
           "..####....####..", "####........####", "####........####", "..####....####..", ".#####....#####.", "...####..####...",
           "..############..", ".####.####.####.", "..##...##...##..", ".......##......." },
  wifi = { "..############..", ".##############.", "###..........###", "................", "....########....", "...##########...",
           "..###......###..", "................", ".....######.....", "....########....", "................", "......####......", "......####......" },
}
-- 頁點（首頁底下的 ○ ● ○）：d 直徑的圓，ring＝只畫 2 px 的環
local function circle_art(d, ring)
  local rows = {}
  local c, r = d / 2, d / 2
  local ri = r - 2
  for y = 0, d - 1 do
    local row = {}
    for x = 0, d - 1 do
      local dx, dy = x + 0.5 - c, y + 0.5 - c
      local q = dx * dx + dy * dy
      local on = q <= r * r and (not ring or q > ri * ri)
      row[#row + 1] = on and "#" or "."
    end
    rows[#rows + 1] = table.concat(row)
  end
  return rows
end
ICONS.dot_on = circle_art(12, false)
ICONS.dot_off = circle_art(12, true)
local icon_cache = {}

local function icon_mask(name)
  local m = icon_cache[name]
  if m then return m end
  local art = ICONS[name]
  local w, h = #art[1], #art
  local bytes = {}
  for y = 1, h do
    local row = art[y]
    for bx = 0, (w + 7) // 8 - 1 do
      local b = 0
      for k = 0, 7 do
        local x = bx * 8 + k + 1
        b = b << 1
        if x <= w and row:sub(x, x) == "#" then b = b | 1 end
      end
      bytes[#bytes + 1] = string.char(b)
    end
  end
  m = { w = w, h = h, bits = table.concat(bytes) }
  icon_cache[name] = m
  return m
end

-- 畫一個小圖示（bell、wifi、chevron_right、gear），左上角在 x, y；回傳寬、高
function U:icon(name, x, y, color)
  local m = icon_mask(name)
  self.els[#self.els + 1] = { kind = "mask", x = x, y = y, w = m.w, h = m.h, color = color or "black", bits = m.bits }
  return m.w, m.h
end

-- 電池圖示：外框＋電量條，右緣在 right、垂直置中在 cy；pct 是 0–100（讀不到就只畫外框）
function U:battery(right, cy, pct)
  local w, h = 24, 12
  local x, y = right - w - 3, cy - h // 2
  self:rect(x, y, w, h, { radius = 2 })
  self:rect(x + w, y + 3, 3, h - 6, { filled = true })
  if pct and pct >= 0 then
    local fill = math.max(1, (w - 6) * math.min(100, pct) // 100)
    self:rect(x + 3, y + 3, fill, h - 6, { filled = true })
  end
  return x
end

local WDAY = { [0] = "日", "一", "二", "三", "四", "五", "六" }
-- 「11月24日 星期二」；還沒有可信的時間就回 nil（不要顯示假日期）
function U.date_text(clock)
  if not clock then return nil end
  local c = clock:now()
  if not c.ok or c.source == "none" then return nil end
  return string.format("%d月%d日 星期%s", c.mo, c.d, WDAY[c.wday] or "")
end

-- 日常狀態列（首頁、全部 App 用）：左邊時間，右邊 [鈴鐺 數字] [Wi-Fi] [電量 %]。回傳鈴鐺的點擊範圍（沒有通知中心時 nil）。
-- o：{ clock =, unread = 數字或 nil（nil＝沒有通知中心）, wifi = true/false/nil, battery = 0–100/nil }
function U:day_bar(o)
  local left = U.clock_text(o.clock)
  if left ~= "" then self:draw_text(16, 8, left, 16) end
  local x = self.W - 16
  local bell
  if o.battery and o.battery >= 0 then
    local t = o.battery .. "%"
    local w = self:draw_text(0, 8, t, 16, { right = x })
    x = x - w - 4
    x = self:battery(x, 18, o.battery) - 10
  end
  if o.wifi ~= nil then
    local w = self:icon("wifi", x - 16, 11, "black")
    if not o.wifi then                                     -- 沒有 Wi-Fi：斜線劃掉
      self.els[#self.els + 1] = { kind = "polyline", points = { x - 17, 27, x + 1, 9 }, stroke = 2, color = "black" }
    end
    x = x - w - 12
  end
  if o.unread ~= nil then
    local bx = x
    if o.unread > 0 then
      local w = self:draw_text(0, 8, tostring(o.unread), 16, { right = x })
      x = x - w - 4
    end
    self:icon("bell", x - 16, 11, "black")
    bell = { x = x - 24, y = 0, w = bx - x + 40, h = 38 }
  end
  self:rect(0, 36, self.W, 2, { filled = true })
  return bell
end

-- 首頁的樞紐標題列（Windows Phone 的 pivot）：三個標題由左到右排，現在這個又粗又大（28 px，疊兩次錯開 1 px 當粗體），其他的小而淡（16 px）。
-- titles：標題的字；cur：現在是第幾個；x、y：標題列的左緣與頂端。回傳每個標題的點擊範圍 { { x, y, w, h }, ... }（點一下就跳過去）和標題列右緣。
function U:pivot_header(titles, cur, x, y)
  local regions = {}
  local gap = 22
  for i, t in ipairs(titles) do
    local big = i == cur
    local px = big and 28 or 16
    local m = self:mask(t, px)
    local w = m and m.w or 0
    local h = m and m.h or px
    local ty = y + (28 - h) // 2 + (big and 0 or 4)
    self:draw_text(x, ty, t, px)
    if big then self:draw_text(x + 1, ty, t, px) w = w + 1 end
    regions[i] = { x = x - 8, y = y - 6, w = w + 16, h = 44 }
    x = x + w + gap
  end
  return regions, x - gap
end

-- 膠囊（兩頭半圓的長條）：外框 1 px；grey＝裡面填 50% 的點（灰色的實體鍵）。給按鍵示意圖用，回傳 mask 元素加進畫面。
local pill_cache = {}
function U:pill(x, y, w, h, grey)
  local key = w .. "x" .. h .. (grey and "g" or "o")
  local m = pill_cache[key]
  if not m then
    local r = h / 2
    local stride = (w + 7) // 8
    local out = {}
    local function inside(px, py, rr)            -- (px, py) 在縮小 rr 的膠囊裡嗎
      local cx = math.min(math.max(px + 0.5, r), w - r)
      local dx, dy = px + 0.5 - cx, py + 0.5 - r
      return dx * dx + dy * dy <= (r - rr) * (r - rr)
    end
    for py = 0, h - 1 do
      for bx = 0, stride - 1 do
        local b = 0
        for k = 0, 7 do
          local px = bx * 8 + k
          b = b << 1
          if px < w and inside(px, py, 0) and (not inside(px, py, 1) or (grey and (px + py) % 2 == 0)) then b = b | 1 end
        end
        out[#out + 1] = string.char(b)
      end
    end
    m = { w = w, h = h, bits = table.concat(out) }
    pill_cache[key] = m
  end
  self.els[#self.els + 1] = { kind = "mask", x = x, y = y, w = m.w, h = m.h, color = "black", bits = m.bits }
end

-- 頁點：n 個圓點排成一排、置中在 cx，現在這一個是實心；cy 是圓心的高度
function U:dots(n, cur, cx, cy)
  local step = 24
  local x0 = cx - (n - 1) * step // 2 - 6
  for i = 1, n do self:icon(i == cur and "dot_on" or "dot_off", x0 + (i - 1) * step, cy - 6, "black") end
end

-- ---- 小工具格子（快照）

local CELL_W = { small = 214, wide = 440 }
local CELL_H = { small = 120, wide = 100 }
U.CELL_W, U.CELL_H = CELL_W, CELL_H
local ROW_GAP, COL_GAP = 12, 12

-- 依序把 entries（{size=, h=, scene=, 元素數}）排進一頁一頁：小格兩欄、整排一欄；放不下（高度或元素數）就換頁。
-- 回傳頁的清單，每頁 { cells = { {entry=, x=, y=, w=, h=}, ... } }。top／bottom 是可用的垂直範圍，elem_budget 是一頁能放的元素數。
function U.pack_cells(entries, left, top, bottom, elem_budget)
  local pages, page = {}, nil
  local y, row_h, open_slot, used = top, 0, false, 0
  local function new_page()
    page = { cells = {} }
    pages[#pages + 1] = page
    y, row_h, open_slot, used = top, 0, false, 0
  end
  for _, e in ipairs(entries) do
    local w = CELL_W[e.size] or CELL_W.small
    local h = e.h or CELL_H[e.size] or CELL_H.small
    local cost = (e.nelems or 8) + 2
    if page == nil then new_page() end
    if e.size == "small" and open_slot and y + 0 >= top and used + cost <= elem_budget then
      -- 接在上一個小格旁邊
      local prev = page.cells[#page.cells]
      page.cells[#page.cells + 1] = { entry = e, x = left + w + COL_GAP, y = prev.y, w = w, h = h }
      row_h = math.max(row_h, h)
      open_slot = false
      used = used + cost
    else
      local ny = y + row_h + ((row_h > 0) and ROW_GAP or 0)
      if ny + h > bottom or used + cost > elem_budget then
        if #page.cells > 0 then new_page() ny = top end
      end
      y = ny
      page.cells[#page.cells + 1] = { entry = e, x = left, y = y, w = w, h = h }
      row_h = h
      open_slot = (e.size == "small")
      used = used + cost
    end
  end
  return pages
end

-- 虛線外框（遠端 app 的快照在主機離線時用）：一個遮罩，8 點一段、4 點空白，2 點粗
local dash_cache = {}
local function dashed_mask(w, h)
  local key = w .. "x" .. h
  if dash_cache[key] then return dash_cache[key] end
  local stride = (w + 7) // 8
  local rows = {}
  for y = 0, h - 1 do rows[y] = {} end
  local function put(x, y) rows[y][x] = true end
  for x = 0, w - 1 do
    if x % 12 < 8 then put(x, 0) put(x, 1) put(x, h - 1) put(x, h - 2) end
  end
  for y = 0, h - 1 do
    if y % 12 < 8 then put(0, y) put(1, y) put(w - 1, y) put(w - 2, y) end
  end
  local out = {}
  for y = 0, h - 1 do
    for bx = 0, stride - 1 do
      local b = 0
      for k = 0, 7 do
        b = b << 1
        if rows[y][bx * 8 + k] then b = b | 1 end
      end
      out[#out + 1] = string.char(b)
    end
  end
  local m = { w = w, h = h, bits = table.concat(out) }
  dash_cache[key] = m
  return m
end

-- 虛線外框（ x, y, w, h ）
function U:dashed(x, y, w, h)
  local m = dashed_mask(w, h)
  self.els[#self.els + 1] = { kind = "mask", x = x, y = y, w = m.w, h = m.h, color = "black", bits = m.bits }
end

-- 圓角外框（2 點粗）
function U:frame(x, y, w, h)
  self:rect(x, y, w, h, { radius = 8 })
  self:rect(x + 1, y + 1, w - 2, h - 2, { radius = 7 })
end

-- 畫一格：外框（2 點粗圓角；remote_off＝遠端 app 而且主機離線 → 虛線）＋快照的元素平移到格子裡（超出格子的元素直接略過）。
-- stamp：右下角的小字（「13:40 的資料」之類），沒有就不畫。回傳畫了幾個元素。
function U:draw_cell(cell, o)
  o = o or {}
  local x0, y0, w, h = cell.x, cell.y, cell.w, cell.h
  local before = #self.els
  if o.remote_off then
    local m = dashed_mask(w, h)
    self.els[#self.els + 1] = { kind = "mask", x = x0, y = y0, w = m.w, h = m.h, color = "black", bits = m.bits }
  else
    self:rect(x0, y0, w, h, { radius = 8 })
    self:rect(x0 + 1, y0 + 1, w - 2, h - 2, { radius = 7 })
  end
  for _, e in ipairs(cell.entry.scene.elements or {}) do
    local c = {}
    for k, v in pairs(e) do c[k] = v end
    if c.kind == "polyline" then
      local pts = {}
      for i, v in ipairs(c.points) do pts[i] = v + ((i % 2 == 1) and x0 or y0) end
      c.points = pts
      self.els[#self.els + 1] = c
    elseif c.x and c.y and c.x < w and c.y < h and (not c.w or c.x + c.w <= w) and (not c.h or c.y + c.h <= h) then
      c.x, c.y = c.x + x0, c.y + y0
      self.els[#self.els + 1] = c
    end
  end
  if o.stamp and o.stamp ~= "" then
    local m = self:mask(o.stamp, 16)
    if m then self:draw_text(0, y0 + h - m.h - 6, o.stamp, 16, { right = x0 + w - 10 }) end
  end
  return #self.els - before
end

-- 讀出所有放在首頁上、有快照的小工具（含畫面）。回傳 entries（給 pack_cells）；hub_up 為 false 時遠端的標成離線。
function U.load_widgets(widget)
  local out = {}
  local r = widget:list()
  if not r.ok then return out end
  for _, w in ipairs(r.widgets) do
    if w.shown and w.has then
      local g = widget:get(w.app)
      if g.ok and g.scene then
        out[#out + 1] = { app = w.app, name = w.name, size = g.size, h = g.h, at = g.at, remote = g.remote,
                          scene = g.scene, nelems = #(g.scene.elements or {}) }
      end
    end
  end
  return out
end

-- 小工具的「更新時間」小字：超過 30 分鐘沒更新才標（at 是 Unix 秒）；遠端而主機離線一律標。回傳字串或 nil。
function U.stamp_text(entry, now, tz_min, hub_up)
  if not entry.at or entry.at <= 0 then return nil end
  local stale = now and (now - entry.at) > 1800
  if not stale and not (entry.remote and not hub_up) then return nil end
  local t = (entry.at + (tz_min or 0) * 60) % 86400
  return string.format("%d:%02d 的資料", t // 3600, (t % 3600) // 60)
end

return U
