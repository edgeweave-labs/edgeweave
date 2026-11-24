-- 設定（SPEC-METALIO §11-5、§11-9）：一層選單＋子頁。系統設定與 App 設定共用同一套畫法：每項只有幾個大選項（分段按鈕），
-- App 的設定頁由系統依 app.toml 的宣告統一畫（App 自己不做設定頁）。值都經 sys.settings 讀寫；改了立刻存、立刻生效。
-- 左鍵（回首頁）由系統攔截；這個 app 裡：中鍵＝上一頁（子頁的第一頁再按＝回上一層）、右鍵＝下一頁；標題左邊的「‹」也能回上一層。
local weave = require "weave"
local sysui = require "sysui"

local ui = sysui.new(weave.need("screen"), weave.need("text"))
local set = weave.need("settings")
local apps_cap = weave.need("apps")
local status = weave.need("status")
local fw = weave.need("fw")
local clock = weave.need("clock")
local touch = weave.need("touch")
local nextk, prevk = weave.need("next"), weave.need("prev")

local W, H = ui.W, ui.H
local M = 20                        -- 左右邊界
local TOP = 108                     -- 內容開始的 y（狀態列 36、標題 28 px）
local BOTTOM = 44                   -- 底部留給頁碼
local SEG_H = 52

local page, back_to = "menu", nil   -- 目前這一頁、「上一層」回哪裡
local app_id = nil                  -- AppSettings 目前看的是哪個 App
local pg = 1                        -- 這一頁的第幾面（內容太長時分面）
local hits = {}                     -- 這一面的點擊區：{ x, y, w, h, fn }
local busy_action = false           -- 有一個改設定的動作正在進行（等回覆）：這段時間的點擊先不理

local function net_text()
  local s = status and status:get()
  if not s or not s.ok then return "" end
  local conn = s.hub and "主機已連上" or "主機離線"
  if s.battery and s.battery >= 0 then return conn .. "　" .. s.battery .. "%" end
  return conn
end

-- ---------------------------------------------------------------- 小零件（回傳這個零件的高度）

local function text_h(str, px, maxw)
  local m = ui:mask(str, px, maxw)
  return m and m.h or px
end

-- 外框 2 px 的圓角框
local function box(x, y, w, h)
  ui:rect(x, y, w, h, { radius = 6 })
  ui:rect(x + 1, y + 1, w - 2, h - 2, { radius = 5 })
end

local function add_hit(x, y, w, h, fn) hits[#hits + 1] = { x = x, y = y, w = w, h = h, fn = fn } end

-- 分段按鈕：labels 是選項的字，sel 是目前選的編號（1 起）；pick(i) 在點下去時呼叫。每個選項平分寬度；字放不下就改成直排（一個選項一列）。
-- 回傳用掉的高度。
local function segmented(x, y, w, labels, sel, pick)
  local n = #labels
  local cell = w // n
  local fits = true
  for _, l in ipairs(labels) do
    local m = ui:mask(l, 16)
    if m and m.w + 16 > cell then fits = false end
  end
  if fits then
    box(x, y, w, SEG_H)
    for i, l in ipairs(labels) do
      local cx = x + (i - 1) * cell
      local cw = (i == n) and (w - cell * (n - 1)) or cell
      local m = ui:mask(l, 16)
      local ty = y + (SEG_H - (m and m.h or 16)) // 2
      if i == sel then
        ui:rect(cx + 2, y + 2, cw - 4, SEG_H - 4, { filled = true })
        ui:draw_text(cx + cw // 2, ty, l, 16, { center = true, color = "white" })
      else
        ui:draw_text(cx + cw // 2, ty, l, 16, { center = true })
      end
      if i > 1 then ui:rect(cx, y + 2, 1, SEG_H - 4, { filled = true }) end
      add_hit(cx, y, cw, SEG_H, function() pick(i) end)
    end
    return SEG_H
  end
  local rh = 48
  for i, l in ipairs(labels) do
    local ry = y + (i - 1) * rh
    ui:rect(x, ry, w, rh, { radius = 6 })
    if i == sel then
      ui:rect(x + 3, ry + 3, w - 6, rh - 6, { filled = true, radius = 4 })
      ui:draw_text(x + 16, ry + (rh - text_h(l, 16)) // 2, l, 16, { color = "white", max_width = w - 32 })
    else
      ui:draw_text(x + 16, ry + (rh - text_h(l, 16)) // 2, l, 16, { max_width = w - 32 })
    end
    add_hit(x, ry, w, rh, function() pick(i) end)
  end
  return #labels * rh
end

local function seg_height(labels)
  local cell = (W - 2 * M) // #labels
  for _, l in ipairs(labels) do
    local m = ui:mask(l, 16)
    if m and m.w + 16 > cell then return #labels * 48 end
  end
  return SEG_H
end

-- ---------------------------------------------------------------- 積木：每個積木 { h = 高度, draw = function(y) }，依序排下來、放不下就分面

local function b_note(str)
  local h = text_h(str, 16, W - 2 * M) + 16
  return { h = h, draw = function(y) ui:draw_text(M, y + 4, str, 16, { max_width = W - 2 * M }) end }
end

local function b_section(str)
  return { h = 34, draw = function(y) ui:draw_text(M, y + 8, str, 16) end }
end

-- 分隔線（粗）
local function b_rule()
  return { h = 6, draw = function(y) ui:rect(M, y + 2, W - 2 * M, 2, { filled = true }) end }
end

-- 選一個：label（16 px）在上、分段按鈕在下
local function b_choice(label, labels, sel, pick)
  local sh = seg_height(labels)
  return { h = 28 + sh + 16, draw = function(y)
    ui:draw_text(M, y + 4, label, 16)
    segmented(M, y + 28, W - 2 * M, labels, sel, pick)
  end }
end

-- 開／關：label 在左、兩段按鈕在右
local function b_toggle(label, on, pick)
  return { h = 68, draw = function(y)
    local m = ui:mask(label, 16, W - 2 * M - 170)
    ui:draw_text(M, y + 8 + (SEG_H - (m and m.h or 16)) // 2, label, 16, { max_width = W - 2 * M - 170 })
    segmented(W - M - 160, y + 8, 160, { "開", "關" }, on and 1 or 2, function(i) pick(i == 1) end)
  end }
end

-- 數字：label 在上、［－］值［＋］在下
local function b_number(label, value, unit, lo, hi, step, pick)
  return { h = 28 + SEG_H + 16, draw = function(y)
    ui:draw_text(M, y + 4, label, 16)
    local by = y + 28
    local bw = 84
    box(M, by, bw, SEG_H)
    box(W - M - bw, by, bw, SEG_H)
    ui:draw_text(M + bw // 2, by + 6, "－", 28, { center = true })
    ui:draw_text(W - M - bw // 2, by + 6, "＋", 28, { center = true })
    local str = tostring(value) .. ((unit and unit ~= "") and (" " .. unit) or "")
    ui:draw_text(W // 2, by + 10, str, 28, { center = true })
    if value > lo then add_hit(M, by, bw, SEG_H, function() pick(math.max(lo, value - step)) end) end
    if value < hi then add_hit(W - M - bw, by, bw, SEG_H, function() pick(math.min(hi, value + step)) end) end
  end }
end

-- 文字：只顯示（裝置沒有鍵盤，不能在這裡改）
local function b_text(label, value)
  local shown = value ~= "" and value or "（空的）"
  return { h = 28 + 52 + 16, draw = function(y)
    ui:draw_text(M, y + 4, label, 16)
    ui:rect(M, y + 28, W - 2 * M, 52, { radius = 6 })
    ui:draw_text(M + 12, y + 28 + (52 - text_h(shown, 16)) // 2, shown, 16, { max_width = W - 2 * M - 24 })
  end }
end

-- 選單的一列：標題（28 px）、說明（16 px）、右邊的「›」或標記
local function b_row(title, sub, fn, tag)
  return { h = 80, draw = function(y)
    ui:rect(M, y + 79, W - 2 * M, 1, { filled = true })
    ui:draw_text(M, y + 8, title, 28)
    if sub and sub ~= "" then ui:draw_text(M, y + 46, sub, 16, { max_width = W - 2 * M - 70 }) end
    if tag then
      local w = ui:draw_text(0, y + 12, tag, 16, { right = W - M })
      ui:rect(W - M - w - 10, y + 8, w + 20, 28, { filled = true, radius = 6 })
      ui:draw_text(0, y + 14, tag, 16, { right = W - M - 0, color = "white" })
    elseif fn then
      ui:draw_text(0, y + 18, "›", 28, { right = W - M })
    end
    if fn then add_hit(0, y, W, 80, fn) end
  end }
end

-- 唯讀的一列：左邊名字、右邊值
local function b_kv(label, value, last)
  return { h = 52, draw = function(y)
    ui:draw_text(M, y + 16, label, 16)
    ui:draw_text(0, y + 16, value, 16, { right = W - M })
    ui:rect(M, y + 51, W - 2 * M, last and 2 or 1, { filled = true })
  end }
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
  local conn = s.ok and (s.wifi and "Wi-Fi 已連線" or "Wi-Fi 沒有連線") or "Wi-Fi"
  local function v(k) return it[k] and it[k].value or "" end
  return {
    b_row("網路", conn, function() go("net") end),
    b_row("按鍵", "音量鍵：" .. v("vol"), function() go("keys") end),
    b_row("顯示", "殘影清除：" .. v("afterimage"), function() go("display") end),
    b_row("省電", "待機 " .. v("standby") .. ((s.ok and s.battery and s.battery >= 0) and (" · 電量 " .. s.battery .. "%") or ""), function() go("power") end),
    b_row("通知", "要我決定的：" .. v("notify"), function() go("notify") end),
    b_row("App", napps .. " 個", function() go("apps") end),
    b_row("系統與更新", (s.ok and s.version or "") .. (s.ok and (s.hub and " · 已連上主機" or " · 主機離線") or ""), function() go("sys") end),
  }
end

local function net_blocks()
  local s = status and status:get() or {}
  local wifi = s.ok and s.wifi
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
  box(x0, y0, DEV.w, dh)                                                  -- 機身
  ui:rect(sx, sy, DEV.sw, DEV.sh, { radius = 3 })                         -- 螢幕（內縮）
  local ky = sy + DEV.sh + 24                                             -- 下緣觸控鍵的中心高度
  local function kx(px) return sx + px * DEV.sw // 480 end                -- 觸控鍵的 x（原生座標 80、240、400）
  ui:rect(kx(80) - 8, ky - 8, 16, 16, { filled = true, radius = 8 })      -- 1：橘色圓鍵
  ui:pill(kx(240) - 14, ky - 6, 28, 12, true)                             -- 2：灰色膠囊
  ui:pill(kx(400) - 14, ky - 6, 28, 12, true)                             -- 3：灰色膠囊
  for i, p in ipairs({ { "1", 80 }, { "2", 240 }, { "3", 400 } }) do
    ui:draw_text(kx(p[2]), ky + 12, p[1], 16, { center = true })
  end
  for _, k in ipairs(SIDE_KEYS) do                                        -- 右側邊緣的四顆（凸出機身一點點）
    local by = sy + k[2] * DEV.sh // 800
    local bh = k[3] * DEV.sh // 800
    ui:rect(x0 + DEV.w - 2, by, 7, bh, { filled = true, radius = 2 })
    ui:draw_text(x0 + DEV.w + 10, by + (bh - 16) // 2, k[1], 16)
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
        local _, h = ui:draw_text(lx, ly, l, 16, { max_width = W - lx - M })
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

-- 動作按鈕：點一下做一件事（不是設定值）
local function b_action(label, fn)
  return { h = 76, draw = function(y)
    box(M, y + 12, 200, 52)
    ui:draw_text(M + 100, y + 12 + (52 - text_h(label, 16)) // 2, label, 16, { center = true })
    add_hit(M, y + 12, 200, 52, fn)
  end }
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
      ui:rect(M, y + 63, W - 2 * M, 1, { filled = true })
      ui:draw_text(M, y + 18, a.name, 28, { max_width = W - 2 * M - 130 })
      local w = ui:draw_text(0, y + 24, tag, 16, { right = W - M - 8 })
      ui:rect(W - M - w - 16, y + 16, w + 16, 32, { radius = 5 })
      if not remote then add_hit(0, y, W, 64, function() app_id = a.id back_to = "apps" go("app") end) end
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
    blocks[#blocks + 1] = b_kv(p.label, p.value, i == #r.perms)
  end
  blocks[#blocks + 1] = { h = 76, draw = function(y)
    box(M, y + 12, 200, 52)
    ui:draw_text(M + 100, y + 12 + (52 - text_h("恢復預設", 16)) // 2, "恢復預設", 16, { center = true })
    add_hit(M, y + 12, 200, 52, function()
      local res = set:app_reset(app_id)
      if not res.ok then weave.log("恢復不了：" .. tostring(res.error)) end
      go("app")
    end)
  end }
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
    blocks[#blocks + 1] = b_kv("主機", s.hub and "已連上" or "離線")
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
  hits = {}
  local p = PAGES[page]
  local blocks = p.build()
  local title, sub = p.title, nil
  if page == "app" then title, sub = app_blocks_title or title, app_blocks_sub end
  -- 分面：一個積木一個積木往下排，這一面放不下就換下一面
  local avail = H - TOP - BOTTOM
  local pages_, cur, used = {}, {}, 0
  for _, b in ipairs(blocks) do
    if used + b.h > avail and #cur > 0 then
      pages_[#pages_ + 1] = cur
      cur, used = {}, 0
    end
    cur[#cur + 1] = b
    used = used + b.h
  end
  pages_[#pages_ + 1] = cur
  if pg > #pages_ then pg = #pages_ end
  if pg < 1 then pg = 1 end

  ui:status_bar(sysui.clock_text(clock), net_text())
  local tx = M
  if up_page() then
    ui:draw_text(M, 46, "‹", 28)
    tx = M + 32
    add_hit(0, 40, 200, 64, function() go(up_page()) end)
  end
  local tw = ui:draw_text(tx, 46, title, 28, { max_width = W - tx - 90 })
  if sub and sub ~= "" then ui:draw_text(tx + tw + 12, 58, sub, 16) end
  ui:rect(M, TOP - 6, W - 2 * M, 2, { filled = true })
  local y = TOP
  for _, b in ipairs(pages_[pg]) do
    b.draw(y)
    y = y + b.h
  end
  if #pages_ > 1 then
    ui:draw_text(0, H - 34, pg .. " / " .. #pages_, 16, { right = W - M })
  end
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
weave.every(60, draw)       -- 狀態列的時間與電量：每分鐘重畫（畫面沒變時節點不刷新）

if nextk then nextk:on("event", function(e) if e == "click" then turn(1) end end) end
if prevk then prevk:on("event", function(e) if e == "click" then go_up() end end) end
if touch then
  touch:on("event", function(t)
    if t.kind ~= "tap" or busy_action then return end
    for i = #hits, 1, -1 do                          -- 後畫的在上面
      local h = hits[i]
      if t.x >= h.x and t.x < h.x + h.w and t.y >= h.y and t.y < h.y + h.h then
        busy_action = true
        local ok, err = pcall(h.fn)
        busy_action = false
        if not ok then weave.log("設定頁的動作出錯：" .. tostring(err)) end
        return
      end
    end
  end)
end
