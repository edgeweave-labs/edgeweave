-- 關於本機：版本、開機分區、Wi-Fi 與主機連線、電量、開機次數。全部白話中文，不顯示代號。
local weave = require "weave"
local sysui = require "sysui"

local ui = sysui.new(weave.need("screen"), weave.need("text"))
local status = weave.need("status")
local fw = weave.need("fw")
local clock = weave.need("clock")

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
  local out = { { "名稱", s.name }, { "版本", s.version } }
  if fw then
    local f = fw:status()
    if f.ok then
      local slot = SLOT[f.slot] or f.slot
      if f.pending then slot = slot .. "　新版還沒確認" end
      out[#out + 1] = { "目前執行的分區", slot }
    end
  end
  out[#out + 1] = { "Wi-Fi", s.wifi and "已連線" or "沒有連線" }
  out[#out + 1] = { "主機", s.hub and "已連上" or "離線" }
  out[#out + 1] = { "電量", s.battery >= 0 and (s.battery .. "%") or "讀不到" }
  local boots = s.boots > 0 and (s.boots .. " 次") or "不知道"
  if s.reset ~= "" and RESET[s.reset] then boots = boots .. "（這次：" .. RESET[s.reset] .. "）" end
  out[#out + 1] = { "開機次數", boots }
  out[#out + 1] = { "已經開著", duration(s.uptime_s) }
  if s.heap_free_kb >= 0 then out[#out + 1] = { "剩餘記憶體", s.heap_free_kb .. " KB" } end
  return out
end

local function draw_once()
  local s = status:get()
  ui:status_bar(sysui.clock_text(clock), (s.ok and s.hub) and "主機已連上" or "主機離線")
  ui:draw_text(20, 54, "關於本機", 28)
  local y = 112
  ui:rect(20, y - 6, ui.W - 40, 2, { filled = true })
  for _, r in ipairs(rows()) do
    ui:draw_text(24, y + 6, r[1], 16)
    ui:draw_text(24, y + 28, r[2], 28, { max_width = ui.W - 48 })
    y = y + 70
    ui:rect(20, y - 6, ui.W - 40, 1, { filled = true })
  end
  ui:flush()
end

local function draw() ui:redraw(draw_once) end
draw()
weave.every(30, draw)       -- 數字會變（電量、連線、開了多久）：每 30 秒重畫；內容沒變時節點不會刷新面板
