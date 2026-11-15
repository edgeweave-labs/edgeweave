local weave = require "weave"
local screens = weave.need("screen")
for _, s in ipairs(screens) do
  local w, h = s.spec.width, s.spec.height
  local res = s:show({
    background = "white",
    elements = {
      { kind = "text", x = 8, y = 8, text = "Hello", tier = "medium", color = "black" },
      { kind = "rect", x = 8, y = 40, w = w - 16, h = 30, color = "black", filled = false },
      { kind = "rect", x = w - 30, y = h - 50, w = 70, h = 30, color = "black", filled = true },
      { kind = "polyline", points = { 8, h - 20, 60, h - 60, 100, h - 30 }, stroke = 2, color = "black" },
    },
  })
  if not res.ok then weave.log("螢幕 " .. s.node .. " 拒絕了場景：", res.error) end
end
