-- 關於本機：版本、開機分區、Wi-Fi 與主機連線、電量、開機次數。全部白話中文，不顯示代號。
-- 同時發布首頁的「本機」小格（ui.widget）：電量與連線。系統在回首頁之前讓這個 app 安靜地跑一下（weave.settings.pass），只發布、不畫整頁。
local weave = require "weave"

local ui = weave.ui.new(weave.need("screen"), weave.need("text"))
local status = weave.need("status")
local net = weave.need("net")
local fw = weave.need("fw")
local clock = weave.need("clock")
local chrome = weave.need("chrome")
local widget = weave.need("widget")

local SLOT = { factory = "救援映像", ota_0 = "一般（A）", ota_1 = "一般（B）" }
local RESET = {
  power_on = "接上電源", software = "重新啟動", deep_sleep = "睡眠醒來", external = "按鍵重置", usb = "USB 重置",
  panic = "當機後重開", int_wdt = "當機後重開", task_wdt = "當機後重開", other_wdt = "當機後重開", cpu_lockup = "當機後重開",
  brownout = "電壓太低重開", sdio = "重新啟動", jtag = "重新啟動", efuse = "重新啟動", pwr_glitch = "電壓不穩重開",
}

local function duration(s)
  if s < 60 then return s .. " 秒" end
  if s < 3600 then return (s // 60) .. " 分鐘" end
  return (s // 3600) .. " 小時 " .. ((s % 3600) // 60) .. " 分鐘"
end

local function rows()
  local s = status:get()
  if not s.ok then return { { "狀態", "讀不到：" .. tostring(s.error) } } end
  local out = { { "版本", s.version } }        -- 節點名稱是主機那邊用來認這台裝置的代號，不顯示
  if fw then
    local f = fw:status()
    if f.ok then
      local slot = SLOT[f.slot] or f.slot
      if f.pending then slot = slot .. "　新版還沒確認" end
      out[#out + 1] = { "目前執行的分區", slot }
    end
  end
  local n = net:get()
  out[#out + 1] = { "Wi-Fi", (n.ok and n.link == "wifi") and "已連線" or "沒有連線" }
  out[#out + 1] = { "主機", (n.ok and n.hub) and "已連上" or "離線" }
  out[#out + 1] = { "電量", s.battery >= 0 and (s.battery .. "%") or "讀不到" }
  local boots = s.boots > 0 and (s.boots .. " 次") or "不知道"
  if s.reset ~= "" and RESET[s.reset] then boots = boots .. "（這次：" .. RESET[s.reset] .. "）" end
  out[#out + 1] = { "開機次數", boots }
  out[#out + 1] = { "已經開著", duration(s.uptime_s) }
  if s.heap_free_kb >= 0 then out[#out + 1] = { "剩餘記憶體", s.heap_free_kb .. " KB" } end
  return out
end

-- 首頁的「本機」小格（214×120，以格子左上角為原點）：電量大字、下面兩行連線狀態
local function publish_widget()
  local s = status:get()
  if not s.ok then return end
  local n = net:get()
  ui.els = {}
  ui:text(14, 10, "本機", 16)
  ui:text(14, 32, s.battery >= 0 and (s.battery .. "%") or "－", 28)
  ui:text(14, 72, (n.ok and n.hub) and "主機已連上" or "主機離線", 16)
  ui:text(14, 94, (n.ok and n.link == "wifi") and "Wi-Fi 已連線" or "沒有 Wi-Fi", 16)
  local r = widget:publish("small", { background = "white", elements = ui:take() })
  if not r.ok then weave.log("小工具發布失敗：" .. tostring(r.error)) end
end

local ROW_H = 80          -- 每一列的高度：名稱（16 px）、值（28 px）、下面一條線，值和線之間留 14 點以上（舊版 70 點時 28 px 的字壓到線）

local function draw_once()
  ui.els = {}
  local y = chrome:get().rect.y                     -- 狀態列與標題列（「關於本機」）是系統的，內容從可用矩形的上緣開始
  for _, r in ipairs(rows()) do
    ui:text(24, y + 8, r[1], 16)
    ui:text(24, y + 28, r[2], 28, { max_width = ui.W - 48 })
    y = y + ROW_H
    ui:rect(20, y, ui.W - 40, 1, { filled = true })
  end
  ui:flush()
end

local function draw() ui:redraw(draw_once) end

if weave.settings.pass == "1" then
  publish_widget()                  -- 只更新快照，不畫畫面（系統接著請它結束）
else
  publish_widget()
  ui.els = {}
  draw()
  if clock then clock:on("minute", function() publish_widget() draw() end) end   -- 數字會變（電量、連線、開了多久）：每分鐘重畫；內容沒變時節點不會刷新面板
  net:on("changed", function() publish_widget() draw() end)   -- Wi-Fi 或主機連線一翻轉就馬上更新快照和這一頁，不等下一分鐘
end
