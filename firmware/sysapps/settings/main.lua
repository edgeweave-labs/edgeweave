local weave = require "weave"

local ui = weave.ui.new(weave.need("screen"), weave.need("text"))
local set = weave.need("settings")
local apps_cap = weave.need("apps")
local status = weave.need("status")
local net = weave.need("net")
local fw = weave.need("fw")
local clock = weave.need("clock")
local chrome = weave.need("chrome")
local touch = weave.need("touch")
local nextk, prevk = weave.need("next"), weave.need("prev")

local W, H = ui.W, ui.H
local M = 20                        -- 左右邊界
local BOTTOM = 44                   -- 底部留給頁碼

local page, back_to = "menu", nil   -- 目前這一頁、「上一層」回哪裡
local app_id = nil                  -- AppSettings 目前看的是哪個 App
local pg = 1                        -- 這一頁的第幾面（內容太長時分面）
local busy_action = false           -- 有一個改設定的動作正在進行（等回覆）：這段時間的點擊先不理

local function netinfo()
  local n = net and net:get()
  return (n and n.ok) and n or {}
end

-- ---------------------------------------------------------------- 積木：每個積木 { h = 高度, draw = function(y) }，依序排下來、放不下就分面。零件都是 weave.ui 的（一份）。

local CW = W - 2 * M                 -- 內容寬

local function b_note(str)
  return { h = ui:text_h(str, 16, CW) + 16, draw = function(y) ui:text(M, y + 4, str, 16, { max_width = CW }) end }
end

local function b_section(str)
  return { h = 34, draw = function(y) ui:section(M, y, str) end }
end

local function b_choice(label, labels, sel, pick)
  return { h = ui:choice_h(labels, CW), draw = function(y) ui:choice(M, y, CW, label, labels, sel, pick) end }
end

local function b_toggle(label, on, pick)
  return { h = 68, draw = function(y) ui:toggle(M, y, CW, label, on, pick) end }
end

local function b_number(label, value, unit, lo, hi, step, pick)
  return { h = 96, draw = function(y) ui:stepper(M, y, CW, label, value, unit, lo, hi, step, pick) end }
end

local function b_text(label, value)
  return { h = 96, draw = function(y) ui:field(M, y, CW, label, value) end }
end

local function b_row(title, sub, fn, tag)
  return { h = 80, draw = function(y) ui:row(M, y, CW, title, sub, { fn = fn, tag = tag }) end }
end

local function b_kv(label, value, last)
  return { h = 52, draw = function(y) ui:kv(M, y, CW, label, value, last) end }
end

-- 動作按鈕：點一下做一件事（不是設定值）
local function b_action(label, fn)
  return { h = 76, draw = function(y) ui:button(M, y + 12, 200, 52, label, { fn = fn }) end }
end

-- ---------------------------------------------------------------- 資料（每一頁畫之前重新讀；值以裝置上存的為準）

local function sys_items()
  local r = set:system()
  local by = {}
  if r.ok then
    for _, it in ipairs(r.items) do by[it.key] = it end
  end
  return by
end

local function index_of(it)
  if not it then return 1 end
  for i, o in ipairs(it.options) do if o == it.value then return i end end
  return 1
end

local function set_system(key, value)
  local r = set:set(key, value)
  if not r.ok then weave.log("改不了 " .. key .. "：" .. tostring(r.error)) end
end

-- ---------------------------------------------------------------- 各頁

local go   -- 前向宣告：切換頁面

local function menu_blocks()
  local it = sys_items()
  local s = status and status:get() or {}
  local apps = apps_cap:list()
  local napps = 0
  if apps.ok then for _, a in ipairs(apps.apps) do if a.id:sub(1, 1) ~= "~" then napps = napps + 1 end end end
  local n = netinfo()
  local conn = n.link == "wifi" and "Wi-Fi 已連線" or "Wi-Fi 沒有連線"
  local function v(k) return it[k] and it[k].value or "" end
  return {
    b_row("網路", conn, function() go("net") end),
    b_row("按鍵", "音量鍵：" .. v("vol"), function() go("keys") end),
    b_row("顯示", "殘影清除：" .. v("afterimage"), function() go("display") end),
    b_row("省電", "待機 " .. v("standby") .. ((s.ok and s.battery and s.battery >= 0) and (" · 電量 " .. s.battery .. "%") or ""), function() go("power") end),
    b_row("通知", "要我決定的：" .. v("notify"), function() go("notify") end),
    b_row("App", napps .. " 個", function() go("apps") end),
    b_row("系統與更新", (s.ok and s.version or "") .. (n.hub and " · 已連上主機" or " · 主機離線"), function() go("sys") end),
  }
end

local function net_blocks()
  local s = status and status:get() or {}
  local wifi = netinfo().link == "wifi"
  return {
    b_section("Wi-Fi"),
    b_kv("目前", wifi and "已連線" or "沒有連線"),
    b_section("4G"),
    b_kv("卡槽", "還沒開放"),
    b_section("借網路"),
    b_kv("狀態", "還沒開放", true),
  }
end

-- 按鍵頁的示意圖：照實機畫（機身是直立的圓角長方形，寬高比約 0.59；螢幕內縮、上左右的邊一樣細，佔機身高度的上面 82%；
-- 螢幕下面的邊框裡只有三顆觸控鍵：左邊圓鍵＝1，右邊約 55% 的寬度是兩顆一樣大的橫向膠囊，中間那顆＝2、最右邊那顆＝3；
-- 機身右緣凸出一點點的側鍵由上到下：短鍵 4（18–23%）、長的音量搖桿 5＋6（33–50%，中間一條分隔線）、小鍵 7（60–63%））。
-- 編號：1、2、3 在機身下面、各自對齊那顆鍵的中心；4 到 7 在側鍵右邊、機身外面；機身裡面不放任何字。
-- 位置照實體順序（左、中、右）排，不是觸控晶片的座標（那是固定值、不等於幾何位置，見 boards/metalio-e-ink4.toml 的 [pins.vkeys]）。
-- 1 位元的面板沒有顏色：橘色圓鍵畫成實心黑圓，灰色膠囊畫成外框加半色調（一半的點）。
local DEV = { w = 150, h = 254, edge = 7, screen_pct = 82 }                -- 機身 150 x 254（0.59）；螢幕上、左、右各內縮 7 px，高度到機身的 82%
local SIDE_KEYS = {                                                     -- 右側鍵：頂端與底端佔機身高度的 %、標籤（搖桿有兩個）
  { top = 18, bot = 23, labels = { "4" } },
  { top = 33, bot = 50, labels = { "5", "6" }, divider = true },
  { top = 60, bot = 63, labels = { "7" } },
}
local KEY_ROW_H = 22                                                    -- 機身下面那排 1 2 3 的高度（含和機身之間的空隙）

local function keys_diagram(x0, y0)
  local w, h = DEV.w, DEV.h
  local sw, sh = w - 2 * DEV.edge, h * DEV.screen_pct // 100 - DEV.edge
  local sx, sy = x0 + DEV.edge, y0 + DEV.edge
  ui:box(x0, y0, w, h)                                                    -- 機身（只有外框）
  ui:rect(sx, sy, sw, sh, { radius = 3 })                                 -- 螢幕（內縮，細框）
  local bezel_top = sy + sh
  local ky = bezel_top + (y0 + h - bezel_top) // 2                        -- 下緣觸控鍵的中心高度
  local zone_x = x0 + w * 45 // 100                                       -- 右邊 55% 放兩顆膠囊
  local gap = 6
  local pw, ph = (x0 + w - DEV.edge - zone_x - gap) // 2, 14
  local kx = { x0 + w * 20 // 100, zone_x + pw // 2, zone_x + pw + gap + pw // 2 }   -- 1、2、3 的中心 x
  ui:rect(kx[1] - 8, ky - 8, 16, 16, { filled = true, radius = 8 })      -- 1：橘色圓鍵（實心黑）
  ui:pill(kx[2] - pw // 2, ky - ph // 2, pw, ph, true)                    -- 2：灰色膠囊
  ui:pill(kx[3] - pw // 2, ky - ph // 2, pw, ph, true)                    -- 3：灰色膠囊
  for i = 1, 3 do                                                         -- 編號在機身下面、對著各自的鍵
    ui:text(kx[i], y0 + h + 4, tostring(i), 16, { center = true })
  end
  for _, k in ipairs(SIDE_KEYS) do                                        -- 右側邊緣（凸出機身一點點），標籤在機身外面
    local by, bh = y0 + h * k.top // 100, h * (k.bot - k.top) // 100
    ui:rect(x0 + w - 2, by, 7, bh, { filled = true, radius = 1 })
    if k.divider then ui:rect(x0 + w, by + bh // 2, 5, 2, { filled = true, color = "white" }) end
    local n = #k.labels
    for i, label in ipairs(k.labels) do
      local cy = by + bh * (2 * i - 1) // (2 * n)
      ui:text(x0 + w + 12, cy - 9, label, 16)
    end
  end
  return h + KEY_ROW_H
end

local function keys_blocks()
  local it = sys_items()
  -- 只列全域的功能：細節操作由各個 App 自己定義（有定義的 App 會在螢幕最下方、對著那顆鍵的位置印出功能）
  local legend = { "1 主畫面", "2 上一頁", "3 下一頁", "4 個人助理", "5/6 音量", "7 電源 待機；長按關機" }
  local lx = M + DEV.w + 50
  local top_h = DEV.h + KEY_ROW_H + 22
  return {
    { h = top_h, draw = function(y)
      keys_diagram(M, y + 6)
      local ly = y + 12
      for _, l in ipairs(legend) do
        local _, h = ui:text(lx, ly, l, 16, { max_width = W - lx - M })
        ly = ly + math.max(h, 16) + 22
      end
    end },
    b_choice("音量鍵", it.vol and it.vol.options or {}, index_of(it.vol), function(i) set_system("vol", it.vol.options[i]) go("keys") end),
  }
end

-- 一頁上的系統設定選項：每一項一個積木，鍵的清單就是那一頁的內容（搬一項到別頁＝把它的鍵搬到別頁的清單）。
local function choice_blocks(keys)
  local items = sys_items()
  local blocks = {}
  for _, key in ipairs(keys) do
    local it = items[key]
    if it then
      blocks[#blocks + 1] = b_choice(it.label, it.options, index_of(it), function(i) set_system(key, it.options[i]) go(page) end)
    end
  end
  return blocks
end

local function display_blocks()
  local blocks = choice_blocks({ "afterimage" })
  blocks[#blocks + 1] = b_action("清除殘影", function()
    local res = set:clear_afterimage()           -- 這一輪處理完系統就整頁刷新一次（FULL），這一頁不用重畫
    if not res.ok then weave.log("清不了殘影：" .. tostring(res.error)) end
  end)
  return blocks
end

local function power_blocks()
  local s = status and status:get() or {}
  local blocks = choice_blocks({ "standby", "sync" })      -- 同步頻率（sync）：SET-1 之後搬到「主機」那一組時，只搬這個鍵
  if s.ok and s.battery and s.battery >= 0 then
    blocks[#blocks + 1] = b_section("電量")
    blocks[#blocks + 1] = b_kv("目前", s.battery .. "%", true)
  end
  return blocks
end

local function notify_blocks()
  return choice_blocks({ "notify" })
end

local app_blocks_title = nil

local function apps_blocks()
  local r = apps_cap:list()
  local list = {}
  if r.ok then for _, a in ipairs(r.apps) do list[#list + 1] = a end end
  local blocks = {}
  for _, a in ipairs(list) do
    local remote = a.id:sub(1, 1) == "~"
    local tag = (a.tag ~= "" and a.tag) or "內建"
    blocks[#blocks + 1] = { h = 64, draw = function(y)
      ui:rect(M, y + 63, CW, 1, { filled = true })
      ui:text(M, y + 18, a.name, 28, { max_width = CW - 130 })
      local w = ui:text(0, y + 24, tag, 16, { right = W - M - 8 })
      ui:rect(W - M - w - 16, y + 16, w + 16, 32, { radius = 5 })
      if not remote then ui:hotspot(0, y, W, 64, a.id, function() app_id = a.id back_to = "apps" go("app") end) end
    end }
  end
  return blocks
end

local function app_blocks()
  local r = set:app(app_id)
  if not r.ok then
    return { b_note("沒有設定頁") }
  end
  local blocks = {}
  local items = r.items or {}
  blocks[#blocks + 1] = b_section("選項")
  if #items == 0 then blocks[#blocks + 1] = b_note("沒有可以調的選項") end
  for _, it in ipairs(items) do
    local key = it.key
    local function put(v)
      local res = set:app_set(app_id, key, v)
      if not res.ok then weave.log("改不了 " .. key .. "：" .. tostring(res.error)) end
      go("app")
    end
    if it.kind == "choice" then
      local sel = 1
      for i, o in ipairs(it.options) do if o == it.value then sel = i end end
      blocks[#blocks + 1] = b_choice(it.label, it.options, sel, function(i) put(it.options[i]) end)
    elseif it.kind == "toggle" then
      blocks[#blocks + 1] = b_toggle(it.label, it.value == true, put)
    elseif it.kind == "number" then
      blocks[#blocks + 1] = b_number(it.label, it.value, it.unit, it.min, it.max, it.step or 1, put)
    else
      blocks[#blocks + 1] = b_text(it.label, tostring(it.value))
    end
  end
  if r.home ~= nil then
    blocks[#blocks + 1] = b_section("首頁小工具")
    blocks[#blocks + 1] = b_choice("放在首頁", { "不放", "放上首頁" }, r.home and 2 or 1, function(i)
      local res = set:app_home(app_id, i == 2)
      if not res.ok then weave.log("改不了首頁位置：" .. tostring(res.error)) end
      go("app")
    end)
  end
  blocks[#blocks + 1] = b_section("權限")
  for i, p in ipairs(r.perms or {}) do
    if p.key and p.options then                       -- 非系統的 App：自動／先問我／不允許
      local sel = 1
      for j, o in ipairs(p.options) do if o == p.value then sel = j end end
      blocks[#blocks + 1] = b_choice(p.label, p.options, sel, function(j)
        local res = set:app_perm(app_id, p.key, p.options[j])
        if not res.ok then weave.log("改不了權限：" .. tostring(res.error)) end
        go("app")
      end)
    else
      blocks[#blocks + 1] = b_kv(p.label, p.value, i == #r.perms)
    end
  end
  blocks[#blocks + 1] = b_action("恢復預設", function()
    local res = set:app_reset(app_id)
    if not res.ok then weave.log("恢復不了：" .. tostring(res.error)) end
    go("app")
  end)
  app_blocks_title = (r.name or app_id) .. " 的設定"
  return blocks
end

local function sys_blocks()
  local s = status and status:get() or {}
  local blocks = {}
  if s.ok then
    blocks[#blocks + 1] = b_kv("版本", s.version)
    if fw then
      local f = fw:status()
      if f.ok then
        local slot = ({ factory = "救援映像", ota_0 = "一般（A）", ota_1 = "一般（B）" })[f.slot] or f.slot
        blocks[#blocks + 1] = b_kv("目前執行的分區", slot)
        blocks[#blocks + 1] = b_kv("新版", f.pending and "還沒確認" or "已確認")
      end
    end
    blocks[#blocks + 1] = b_kv("主機", netinfo().hub and "已連上" or "離線")
  end
  local info = set:info()
  if info.ok and info.reboots_24h >= 0 then
    blocks[#blocks + 1] = b_kv("最近 24 小時開機", info.reboots_24h .. " 次", true)
  elseif info.ok then
    blocks[#blocks + 1] = b_kv("最近 24 小時開機", "時鐘未校準", true)
  end
  return blocks
end

local PAGES = {
  menu = { title = "設定", build = menu_blocks },
  net = { title = "網路", build = net_blocks, up = "menu" },
  keys = { title = "按鍵", build = keys_blocks, up = "menu" },
  display = { title = "顯示", build = display_blocks, up = "menu" },
  power = { title = "省電", build = power_blocks, up = "menu" },
  notify = { title = "通知", build = notify_blocks, up = "menu" },
  apps = { title = "App", build = apps_blocks, up = "menu" },
  app = { title = "App 設定", build = app_blocks, up = "apps" },
  sys = { title = "系統與更新", build = sys_blocks, up = "menu" },
}

-- ---------------------------------------------------------------- 畫面

local function up_page()
  local p = PAGES[page]
  if page == "app" and back_to == "apps" then return "apps" end
  return p.up
end

local function draw_once()
  ui:clear_hotspots()
  local p = PAGES[page]
  local blocks = p.build()
  local title = p.title
  if page == "app" then title = app_blocks_title or title end
  -- 標題與返回箭頭（‹）由系統畫在標題列：這裡只告訴系統現在的標題、要不要返回；回來的可用矩形決定內容從哪裡開始
  local rect = chrome:set({ title = title, back = up_page() ~= nil }).rect
  local top = rect.y + 8
  local pages_ = weave.ui.paginate(blocks, H - top - BOTTOM)
  if pg > #pages_ then pg = #pages_ end
  if pg < 1 then pg = 1 end
  local y = top
  for _, b in ipairs(pages_[pg]) do
    b.draw(y)
    y = y + b.h
  end
  ui:page_mark(pg, #pages_, W - M, H - 34)
  ui:flush()
  return #pages_
end

local npages = 1
local function draw() ui:redraw(function() npages = draw_once() end) end

go = function(name)
  if name ~= page then pg = 1 end
  page = name
  draw()
end

local function turn(delta)
  local p = math.max(1, math.min(npages, pg + delta))
  if p ~= pg then pg = p draw() end
end

local function go_up()
  if pg > 1 then turn(-1) return end
  local u = up_page()
  if u then go(u) end
end

-- 從別的 App 的齒輪（或全部 App 清單長按）進來：直接停在那個 App 的設定頁
if weave.settings.open and weave.settings.open ~= "" then
  app_id, page, back_to = weave.settings.open, "app", "apps"
end

draw()
if clock then clock:on("minute", draw) end       -- 每分鐘重畫（電量、連線這類資料）；畫面沒變時節點不刷新

chrome:on("back", function() go_up() end)         -- 標題列的返回箭頭（系統畫、系統判斷點擊）
if nextk then nextk:on("event", function(e) if e == "click" then turn(1) end end) end
if prevk then prevk:on("event", function(e) if e == "click" then go_up() end end) end
if touch then
  touch:on("event", function(t)
    if t.kind ~= "tap" or busy_action then return end
    busy_action = true
    ui:tap(t.x, t.y)
    busy_action = false
  end)
end
