-- 詢問頁：一個「先問我」的 app 第一次用到某類能力（連網路、發通知、控制其他裝置）時，系統把前景換成這一頁（weave.settings.ask＝"app id:權限"）。
-- 兩顆按鈕：允許（這個 app 以後這類能力自動）、不允許（以後都拒絕）；都存在 App 的權限裡（設定 › App 看得到、改得了），答完把那個 app 重新打開。
-- 畫面只有 app 名稱、想做的事、兩顆按鈕。
local weave = require "weave"

local ui = weave.ui.new(weave.need("screen"), weave.need("text"))
local settings, apps, chrome, touch = weave.need("settings"), weave.need("apps"), weave.need("chrome"), weave.need("touch")

local WHAT = { net = "想要連網路", notify = "想要發通知", control = "想要控制其他裝置" }
local target, perm = (weave.settings.ask or ""):match("^([^:]+):(.+)$")

if not target then
  apps:stop()
  return
end

local info = settings:app(target)
local name = (info.ok and info.name) or target

local function answer(value)
  local r = settings:app_perm(target, perm, value)
  if not r.ok then weave.log("存不了權限：" .. tostring(r.error)) end
  apps:launch(target)
end

local function draw()
  local rect = chrome:get().rect
  ui:clear_hotspots()
  ui.els = {}
  local y = rect.y + 40
  local _, h = ui:text(20, y, name, 28, { max_width = 440 })
  ui:text(20, y + h + 12, WHAT[perm] or perm, 28, { max_width = 440 })
  local by = y + h + 12 + 28 + 60
  ui:button(20, by, 210, 64, "允許", { filled = true, px = 20, fn = function() answer("自動") end })
  ui:button(250, by, 210, 64, "不允許", { px = 20, fn = function() answer("不允許") end })
  ui:flush()
end

chrome:set({ title = "權限" })
draw()
touch:on("event", function(t)
  if t.kind == "tap" then ui:tap(t.x, t.y) end
end)
