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

local function b_section(str, sub)
  return { h = 34, draw = function(y)
    local w = ui:draw_text(M, y + 8, str, 16)
    if sub then ui:draw_text(M + w + 8, y + 8, "· " .. sub, 16) end
  end }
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

-- 文字：只顯示（裝置沒有鍵盤；要改用主機或手機）
local function b_text(label, value)
  local shown = value ~= "" and value or "（空的）"
  return { h = 28 + 52 + 40, draw = function(y)
    ui:draw_text(M, y + 4, label, 16)
    ui:rect(M, y + 28, W - 2 * M, 52, { radius = 6 })
    ui:draw_text(M + 12, y + 28 + (52 - text_h(shown, 16)) // 2, shown, 16, { max_width = W - 2 * M - 24 })
    ui:draw_text(0, y + 86, "在主機或手機上改", 16, { right = W - M })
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
    b_row("網路", conn .. " · 4G、借網路 還沒開放", function() go("net") end),
    b_row("按鍵", "音量鍵：" .. v("vol") .. " · 側上鍵：個人助理", function() go("keys") end),
    b_row("顯示", "殘影清除：" .. v("afterimage"), function() go("display") end),
    b_row("省電", "待機 " .. v("standby") .. ((s.ok and s.battery and s.battery >= 0) and (" · 電量 " .. s.battery .. "%") or ""), function() go("power") end),
    b_row("通知", "要我決定的：" .. v("notify") .. " · 其他：只列出", function() go("notify") end),
    b_row("App", napps .. " 個", function() go("apps") end),
    b_row("系統與更新", (s.ok and s.version or "") .. (s.ok and (s.hub and " · 已連上主機" or " · 主機離線") or ""), function() go("sys") end),
    b_note("每一項只有幾個大選項，不放細項。更新由主機推送，新版開不起來會自己退回舊版。"),
  }
end

local function net_blocks()
  local s = status and status:get() or {}
  local wifi = s.ok and s.wifi
  return {
    b_note("依序試：Wi-Fi → 4G → 借網路，自動切換"),
    b_section("Wi-Fi"),
    b_kv("目前", wifi and "已連線" or "沒有連線"),
    b_note("新網路的密碼：在手機助理或主機上輸入，傳過來。"),
    b_section("4G"),
    b_kv("卡槽", "還沒開放"),
    b_section("借網路"),
    b_kv("狀態", "還沒開放", true),
    b_note("借網路走藍牙，向主機或手機借。速度慢，只夠同步文字資料。"),
  }
end

-- 按鍵頁的示意圖：機身外框、螢幕、底部三顆、右側四顆（編號對照下面的說明）
local function keys_diagram(y)
  local x0, y0, w, h = M, y, 150, 250
  box(x0, y0, w, h)
  ui:rect(x0 + 12, y0 + 12, w - 24, h - 64, { radius = 4 })
  ui:draw_text(x0 + w // 2, y0 + 12 + (h - 64) // 2 - 8, "螢幕", 16, { center = true })
  for i = 0, 2 do
    local cx = x0 + 22 + i * 40
    ui:rect(cx, y0 + h - 40, 30, 24, { radius = 8 })
    ui:draw_text(cx + 15, y0 + h - 37, tostring(i + 1), 16, { center = true })
  end
  local bars = { { 30, "4" }, { 76, "5" }, { 108, "6" }, { 150, "7" } }
  for _, b in ipairs(bars) do
    ui:rect(x0 + w + 4, y0 + b[1], 8, 24, { filled = true })
    ui:draw_text(x0 + w + 16, y0 + b[1] + 3, b[2], 16)
  end
end

local function keys_blocks()
  local it = sys_items()
  local vol_own = index_of(it.vol) == 2
  local legend = {
    "1 左　回主畫面；長按＝通知",
    "2 中　上一頁；長按＝跳到第一頁",
    "3 右　下一頁；長按＝連續翻頁",
    "4 側上　個人助理（預留）",
    vol_own and "5 音量＋　給 App 用（調音量）" or "5 音量＋　下一頁",
    vol_own and "6 音量－　給 App 用（調音量）" or "6 音量－　上一頁",
    "7 電源　待機；長按關機",
  }
  local lw = W - (M + 150 + 40) - M
  local lh = 0
  for _, l in ipairs(legend) do lh = lh + text_h(l, 16, lw) + 8 end
  local top_h = math.max(262, lh + 8)
  return {
    { h = top_h, draw = function(y)
      keys_diagram(y + 6)
      local ly = y + 6
      for _, l in ipairs(legend) do
        local _, h = ui:draw_text(M + 150 + 40, ly, l, 16, { max_width = lw })
        ly = ly + h + 8
      end
    end },
    b_choice("音量鍵", it.vol and it.vol.options or {}, index_of(it.vol), function(i) set_system("vol", it.vol.options[i]) go("keys") end),
    b_note("只有 2、3、5、6 能給 App 換頁。左鍵、側上鍵和電源鍵永遠是系統的：左鍵一定回得了主畫面，側上鍵打開個人助理（還沒安裝時按了沒有反應）。"),
  }
end

local function simple_choice_blocks(key, intro, note)
  local it = sys_items()[key]
  local blocks = { b_note(intro) }
  if it then
    blocks[#blocks + 1] = b_choice(it.label, it.options, index_of(it), function(i) set_system(key, it.options[i]) go(page) end)
  end
  if note then blocks[#blocks + 1] = b_note(note) end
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
  local blocks = simple_choice_blocks("afterimage", "電子紙畫面用久了會留下淡淡的殘影。",
    "清除得越多，畫面越乾淨，但更常整頁閃一下、也比較耗電。「平衡」是建議值。")
  blocks[#blocks + 1] = b_section("現在就清", "整頁刷新一次")
  blocks[#blocks + 1] = b_action("清除殘影", function()
    local res = set:clear_afterimage()           -- 這一輪處理完系統就整頁刷新一次（FULL），這一頁不用重畫
    if not res.ok then weave.log("清不了殘影：" .. tostring(res.error)) end
  end)
  return blocks
end

local function power_blocks()
  local s = status and status:get() or {}
  local blocks = simple_choice_blocks("standby", "閒置這麼久，畫面停在最後一頁，進入待機。把待機畫面下方的滑桿往右滑，或按任何一顆鍵就解鎖，剛才的畫面還在。")
  if s.ok and s.battery and s.battery >= 0 then
    blocks[#blocks + 1] = b_section("電量")
    blocks[#blocks + 1] = b_kv("目前", s.battery .. "%", true)
  end
  return blocks
end

local function notify_blocks()
  local blocks = simple_choice_blocks("notify", "只有「要我決定的」事會震動；其他通知只列在通知中心。")
  blocks[#blocks + 1] = b_kv("其他通知", "只列出", true)
  blocks[#blocks + 1] = b_note("通知的來源還沒接上，之後會出現在通知中心。")
  return blocks
end

local app_list_cache = {}
local app_blocks_title, app_blocks_sub = nil, nil

local function apps_blocks()
  local r = apps_cap:list()
  local list = {}
  if r.ok then for _, a in ipairs(r.apps) do list[#list + 1] = a end end
  app_list_cache = list
  local blocks = { b_note("內建 = 系統帶的 · 遠端 = 在主機上跑。點一個 App 看它的設定。") }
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
    return { b_note("這個 App 沒有設定頁：" .. tostring(r.error)) }
  end
  local blocks = {}
  local items = r.items or {}
  blocks[#blocks + 1] = b_section("選項", "App 宣告的")
  if #items == 0 then blocks[#blocks + 1] = b_note("這個 App 沒有可以調的選項。") end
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
  blocks[#blocks + 1] = b_section("權限", "系統管，App 改不了")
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
    blocks[#blocks + 1] = b_kv("最近 24 小時開機", info.reboots_24h .. " 次（含這一次）", true)
  elseif info.ok then
    blocks[#blocks + 1] = b_kv("最近 24 小時開機", "時鐘還沒校準，算不出來", true)
  end
  blocks[#blocks + 1] = b_note("更新由主機推送，不用在這裡操作。新版開不起來會自己退回舊版。")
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
