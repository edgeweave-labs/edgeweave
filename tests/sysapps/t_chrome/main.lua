local weave = require "weave"
local ui = weave.ui.new(weave.need("screen"), weave.need("text"))
local chrome, touch = weave.need("chrome"), weave.need("touch")
local MODES = { "full", "bare", "fullscreen" }
local mode_i = 1

local function draw()
  local r = chrome:get()
  ui.els = {}
  ui:text(r.rect.x + 20, r.rect.y + 10, "內容", 28)
  ui:rect(r.rect.x + 20, r.rect.y + r.rect.h - 70, 440, 60, { radius = 8 })            -- 貼著可用矩形的底
  ui:rect(0, 0, 480, 20, { filled = true })                                              -- 故意畫進狀態列：系統會先擦白
  ui:flush()
  weave.log(string.format("chrome mode=%s rect=%d,%d,%d,%d title=%s back=%s", r.mode, r.rect.x, r.rect.y, r.rect.w, r.rect.h, r.title, tostring(r.back)))
end

draw()
chrome:on("back", function(e) weave.log("back title=" .. e.title) end)
chrome:on("bell", function(e) weave.log("bell unread=" .. e.unread) end)
touch:on("event", function(t)
  if t.kind ~= "tap" then return end
  if t.y > 300 and t.y < 500 then
    mode_i = mode_i % 3 + 1
    chrome:set({ mode = MODES[mode_i] })
  elseif t.y >= 500 then
    chrome:set({ title = "第二頁", back = true })
  end
  draw()
end)
