-- 首頁（小工具）：狀態列（時間、鈴鐺數、電量）、日期（右端「設定」按鈕）、小工具兩欄（小格兩欄、整排一欄），最下面「全部 App ›」。
-- 小工具是各個 App 發布的最後一張快照（ui.widget）：App 沒在跑也照樣顯示，超過 30 分鐘沒更新就標出時間。沒有資料的小工具（行事曆、待辦、主機）
-- 不畫格子、也不放假資料。按鍵：右＝下一頁（最後一頁再按就到「全部 App」）、中＝上一頁（長按＝第一頁）；左鍵（回首頁）由系統攔截。
-- 長按空白處進「編輯首頁」；點小工具開它的 App；點狀態列的鈴鐺開通知；點日期那一行右端的「設定」一下就開設定（不用繞「全部 App」）。
local weave = require "weave"
local sysui = require "sysui"
local L = weave.layout

local ui = sysui.new(weave.need("screen"), weave.need("text"))
local apps = weave.need("apps")
local widget = weave.need("widget")
local notify = weave.need("notify")
local status = weave.need("status")
local clock = weave.need("clock")
local touch = weave.need("touch")
local nextk, prevk = weave.need("next"), weave.need("prev")

local LEFT, TOP, BOTTOM, ELEM_BUDGET = 20, 96, 760, 100
local LONG_S = 0.6
-- 日期那一行右端的「設定」按鈕（畫出來的框 96x48；點擊範圍再放大一點，手指好按）：在狀態列（y 0–38）下面、小工具（TOP＝96）上面
local SET_BTN = { x = 364, y = 44, w = 96, h = 48 }

local pager = L.pager({ total = 1, per_page = 1 })
local pages = {}
local regions = {}

local function launch(id)
  local res = apps:launch(id)
  if not res.ok then weave.log("開不了 " .. tostring(id) .. "：" .. tostring(res.error)) end
end

local function draw_once()
  local entries = sysui.load_widgets(widget)
  pages = sysui.pack_cells(entries, LEFT, TOP, BOTTOM, ELEM_BUDGET)
  pager:set_total(math.max(1, #pages))

  local st = status and status:get() or {}
  local unread = nil
  if notify then
    local r = notify:count()
    unread = r.ok and r.unread or 0
  end
  local c = clock and clock:now() or nil
  local now = (c and c.ok and c.source ~= "none") and c.epoch or nil
  local tz = c and c.tz_offset_min or 0

  regions = {}
  ui.els = {}
  local bell = ui:day_bar({ clock = clock, unread = unread, wifi = st.ok and st.wifi or nil,
                            battery = st.ok and st.battery or nil })
  if bell then regions[#regions + 1] = { x = bell.x, y = bell.y, w = bell.w, h = bell.h, id = "bell", z = 5 } end
  local date = sysui.date_text(clock)
  if date then ui:draw_text(LEFT, 48, date, 28) end
  ui:rect(SET_BTN.x, SET_BTN.y, SET_BTN.w, SET_BTN.h, { radius = 8 })
  local gw = ui:icon("gear", SET_BTN.x + 16, SET_BTN.y + (SET_BTN.h - 16) // 2, "black")
  local lm = ui:mask("設定", 20)
  ui:draw_text(SET_BTN.x + 16 + gw + 8, SET_BTN.y + (SET_BTN.h - (lm and lm.h or 20)) // 2, "設定", 20)
  regions[#regions + 1] = { x = SET_BTN.x - 8, y = SET_BTN.y - 4, w = SET_BTN.w + 16, h = SET_BTN.h + 4, id = "settings", z = 5 }

  local page = pages[pager.page]
  if page == nil then
    -- 沒有任何小工具：說明格
    ui:rect(LEFT, TOP, ui.W - 2 * LEFT, 120, { radius = 8 })
    ui:draw_text(LEFT + 16, TOP + 16, "還沒有小工具", 28)
    ui:draw_text(LEFT + 16, TOP + 60, "App 發布小工具之後會出現在這裡。", 16, { max_width = ui.W - 2 * LEFT - 32 })
  else
    for _, cell in ipairs(page.cells) do
      local e = cell.entry
      ui:draw_cell(cell, { remote_off = e.remote and not st.hub, stamp = sysui.stamp_text(e, now, tz, st.hub) })
      regions[#regions + 1] = { x = cell.x, y = cell.y, w = cell.w, h = cell.h, id = "w:" .. e.app, z = 1 }
    end
  end

  -- 最下面一排：對著三顆蓋板鍵印一行小字（左鍵永遠回首頁，不用印）
  local fy = ui.H - 30
  if pager:pages() > 1 then ui:draw_text(80, fy, pager.page .. " / " .. pager:pages(), 16, { center = true }) end
  if pager.page > 1 then ui:draw_text(240, fy, "‹ 上一頁", 16, { center = true }) end
  local last = pager.page >= pager:pages()
  ui:draw_text(400, fy, last and "全部 App ›" or "下一頁 ›", 16, { center = true })
  regions[#regions + 1] = { x = 320, y = ui.H - 40, w = 160, h = 40, id = "next", z = 2 }
  ui:flush()
end

local function draw() ui:redraw(draw_once) end

local function go_next()
  local changed, edge = pager:key("next", "click")
  if changed then draw() elseif edge == "last" then launch("applist") end
end

draw()
-- 快照每分鐘重讀一次（時間、電量、各 App 的新快照），連線狀態一變就立刻重讀。在第一頁時順便重開首頁，讓系統先把「本機」之類只在這裡更新的快照更新一輪
-- （換頁看到一半時不打斷）；系統隔 20 秒內不會重跑第二輪，畫面沒變時節點不會刷新面板。
local function refresh()
  if pager.page == 1 and #pages <= 1 then launch("home") else draw() end
end
weave.every(60, refresh)
-- Wi-Fi 或主機連線一翻轉，系統就發 changed：馬上更新，不等上面的每分鐘計時器（開機、醒來後幾秒內連上，「本機」小格和狀態列才不會停在「主機離線／沒有 Wi-Fi」一分鐘）。
-- 只有旗標真的變了才會有這個事件；畫面沒變時節點照樣不刷新面板，所以不會多刷墨水屏。
if status then status:on("changed", function() refresh() end) end

if nextk then nextk:on("event", function(e)
  if e == "click" then go_next() elseif e == "long" then pager:key("next", "long") end
end) end
if prevk then prevk:on("event", function(e)
  local changed = pager:key("prev", e)
  if changed then draw() end
end) end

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
      if d and not d.moved and weave.now() - d.at >= LONG_S and L.hit(regions, d.x, d.y) == nil then
        launch("homeedit")                              -- 長按空白處：編輯首頁
      end
    elseif t.kind == "tap" then
      local r = L.hit(regions, t.x, t.y)
      if not r then return end
      if r.id == "bell" then launch("notify")
      elseif r.id == "settings" then launch("settings")
      elseif r.id == "next" then go_next()
      elseif r.id:sub(1, 2) == "w:" then launch(r.id:sub(3)) end
    end
  end)
end
