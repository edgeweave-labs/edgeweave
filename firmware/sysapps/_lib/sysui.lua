-- sysui：系統 app 共用的小畫面工具（文字遮罩、狀態列、標題、分頁）。每個系統 app 建置時都會帶一份（runtime/embed_apps.py 的 _lib）。
-- 只用一般 app 也有的東西：weave.need 拿到的 display.scene 與 raster.text 能力，不碰任何只有裝置才有的 API。
-- 螢幕大小與色盤都從能力的 spec 讀；文字一律經 raster.text（含中文）點陣化成遮罩。
local weave = require "weave"
local U = {}
U.__index = U

function U.new(screen, text)
  local self = setmetatable({}, U)
  self.screen, self.text = screen, text
  self.W, self.H = screen.spec.width, screen.spec.height
  self.els = {}
  self.cache, self.cache_n = {}, 0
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
    if self.cache_n > 80 then self.cache, self.cache_n = {}, 0 end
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

function U:flush()
  local r = self.screen:show({ background = "white", elements = self.els })
  self.els = {}
  if not r.ok then weave.log("畫面被拒絕：" .. tostring(r.error)) end
  return r
end

return U
