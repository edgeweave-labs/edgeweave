local weave = require "weave"
local screen, text, sk = weave.need("screen"), weave.need("text"), weave.need("softkeys")
local touch, nextk, prevk = weave.need("touch"), weave.need("next"), weave.need("prev")
local usable = screen.spec.height

local function mask(str, px, x, y)
  local r = text:render(str, px, 440)
  return { kind = "mask", x = x, y = y, w = r.w, h = r.h, color = "black", bits = r.bits }
end

local function draw()
  local els = {
    mask("第 3 題", 28, 20, 50),
    mask("下列哪一個是電子紙的特性？", 16, 20, 110),
    { kind = "rect", x = 20, y = 150, w = 440, h = 64, color = "black", radius = 8 },
    mask("斷電之後畫面還在", 16, 36, 172),
    { kind = "rect", x = 20, y = 230, w = 440, h = 64, color = "black", radius = 8 },
    mask("一直要重新整理才不會消失", 16, 36, 252),
    { kind = "rect", x = 20, y = usable - 72, w = 440, h = 60, color = "black", radius = 8 },    -- 內容貼著可用高度的底
    { kind = "rect", x = 0, y = 788, w = 480, h = 12, color = "black", filled = true },         -- 故意畫進窄帶：系統會先擦白
  }
  screen:show({ background = "white", elements = els })
end

local function set(labels)
  local r = labels and sk:set(labels) or sk:clear()
  usable = r.usable_h
  weave.log("usable " .. tostring(r.ok) .. " " .. tostring(r.usable_h))
end

set({ k2 = "完成", k3 = "下一題" })
draw()
sk:on("press", function(e) weave.log("softkey " .. e.key .. " " .. e.code) end)
nextk:on("event", function(e) weave.log("global NEXT " .. e) end)
prevk:on("event", function(e) weave.log("global PREV " .. e) end)
touch:on("event", function(t)
  if t.kind ~= "tap" then return end
  if t.y < 300 then set(nil)
  elseif t.x < 240 then set({ k3 = "只有右鍵的標籤太長了會被截掉" })
  else set({ k2 = "完成", k3 = "下一題" }) end
  draw()
end)
