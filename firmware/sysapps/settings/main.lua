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

-- 按鍵頁的示意圖：照實機畫（直立的圓角機身、螢幕內縮、下緣有三顆觸控鍵：左邊橘色圓鍵＝1、右邊兩顆灰色膠囊＝2、3；右側邊緣由上到下是側鍵 4、音量鍵 5＋ 6－、電源鍵 7）。
-- 尺寸比例取自板子檔與關機畫面的實測座標（boards/metalio-e-ink4.toml 的 [pins.vkeys]：觸控鍵在 x＝80、240、400、面板下緣之外；右側鍵在螢幕高度的 146–216、296–372、418–494、560–640 / 800）。
-- 1 位元的面板沒有顏色：橘色圓鍵畫成實心黑圓，灰色膠囊畫成半色調（一半的點）。
local DEV = { w = 142, sw = 126, sh = 210, top = 10, bezel = 62 }          -- 機身 142 x 282（螢幕 126 x 210，比例 480:800）
local SIDE_KEYS = {                                                     -- 右側鍵：編號、頂端（螢幕高度 800 裡的 y）、高度
  { "4", 146, 70 }, { "5", 296, 76 }, { "6", 418, 76 }, { "7", 560, 80 },
}

local function keys_diagram(x0, y0)
  local sx, sy = x0 + (DEV.w - DEV.sw) // 2, y0 + DEV.top
  local dh = DEV.top + DEV.sh + DEV.bezel
  ui:box(x0, y0, DEV.w, dh)                                                  -- 機身
  ui:rect(sx, sy, DEV.sw, DEV.sh, { radius = 3 })                         -- 螢幕（內縮）
  local ky = sy + DEV.sh + 24                                             -- 下緣觸控鍵的中心高度
  local function kx(px) return sx + px * DEV.sw // 480 end                -- 觸控鍵的 x（原生座標 80、240、400）
  ui:rect(kx(80) - 8, ky - 8, 16, 16, { filled = true, radius = 8 })      -- 1：橘色圓鍵
  ui:pill(kx(240) - 14, ky - 6, 28, 12, true)                             -- 2：灰色膠囊
  ui:pill(kx(400) - 14, ky - 6, 28, 12, true)                             -- 3：灰色膠囊
  for i, p in ipairs({ { "1", 80 }, { "2", 240 }, { "3", 400 } }) do
    ui:text(kx(p[2]), ky + 12, p[1], 16, { center = true })
  end
  for _, k in ipairs(SIDE_KEYS) do                                        -- 右側邊緣的四顆（凸出機身一點點）
    local by = sy + k[2] * DEV.sh // 800
    local bh = k[3] * DEV.sh // 800
    ui:rect(x0 + DEV.w - 2, by, 7, bh, { filled = true, radius = 2 })
    ui:text(x0 + DEV.w + 10, by + (bh - 16) // 2, k[1], 16)
  end
  return dh
end

local function keys_blocks()
  local it = sys_items()
  -- 只列全域的功能：細節操作由各個 App 自己定義（有定義的 App 會在螢幕最下方、對著那顆鍵的位置印出功能）
  local legend = { "1 主畫面", "2 上一頁", "3 下一頁", "4 個人助理", "5/6 音量", "7 電源 待機；長按關機" }
  local lx = M + DEV.w + 40
  local top_h = DEV.top + DEV.sh + DEV.bezel + 16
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

local function simple_choice_blocks(key)
  local it = sys_items()[key]
  local blocks = {}
  if it then
    blocks[#blocks + 1] = b_choice(it.label, it.options, index_of(it), function(i) set_system(key, it.options[i]) go(page) end)
  end
  return blocks
end

local function display_blocks()
  local blocks = simple_choice_blocks("afterimage")
  blocks[#blocks + 1] = b_action("清除殘影", function()
    local res = set:clear_afterimage()           -- 這一輪處理完系統就整頁刷新一次（FULL），這一頁不用重畫
    if not res.ok then weave.log("清不了殘影：" .. tostring(res.error)) end
  end)
  return blocks
end

local function power_blocks()
  local s = status and status:get() or {}
  local blocks = simple_choice_blocks("standby")
  if s.ok and s.battery and s.battery >= 0 then
    blocks[#blocks + 1] = b_section("電量")
    blocks[#blocks + 1] = b_kv("目前", s.battery .. "%", true)
  end
  return blocks
end

local function notify_blocks()
  return simple_choice_blocks("notify")
end

local app_list_cache = {}
local app_blocks_title, app_blocks_sub = nil, nil

local function apps_blocks()
  local r = apps_cap:list()
  local list = {}
  if r.ok then for _, a in ipairs(r.apps) do list[#list + 1] = a end end
  app_list_cache = list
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
  app_blocks_sub = (r.tag ~= "" and r.tag) or ""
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
