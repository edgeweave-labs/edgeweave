-- 室內舒適度：每個螢幕輪流顯示溫度、濕度；按任何一個按鈕換頁。
-- 只對「能力」寫：螢幕的尺寸、顏色、字級都從 .spec 讀，layout 函式庫排版。
local weave = require "weave"

local screens = weave.need("screen")
local temp = weave.need("temp")
local humidity = weave.need("humidity")     -- 選用：沒有就是 nil
local buttons = weave.need("buttons")       -- 選用
local text = weave.need("text")             -- 選用

local PAGES = {
  { key = "temp",     zh = "室內", en = "Indoor",   unit = "C" },
  { key = "humidity", zh = "濕度", en = "Humidity", unit = "%RH" },
}

local state = { page = 1, temp = nil, humidity = nil }
local mask_cache = {}

-- 中文標題的遮罩（依這個螢幕建議的大小向 raster.text 要；沒有 raster.text 就回 nil）
local function title_mask(spec, zh)
  if not text then return nil end
  local want = weave.layout.title_size(spec)
  local key = zh .. ":" .. want.px .. ":" .. want.max_width
  if mask_cache[key] == nil then
    local r = text:render(zh, want.px, want.max_width)
    if r.ok then
      mask_cache[key] = r
    else
      weave.log("raster.text 失敗，改用英文標題：", r.error)
      mask_cache[key] = false
    end
  end
  return mask_cache[key] or nil
end

local function scene_for(spec)
  local page = PAGES[state.page]
  return weave.layout.big_number(spec, {
    title = page.en,
    title_mask = title_mask(spec, page.zh),
    value = state[page.key],
    unit = page.unit,
    footer = state.page .. "/" .. #PAGES,
  })
end

-- 重畫所有螢幕。畫的途中又有新事件進來時不重疊，結束後再畫一次。
local drawing, again = false, false
local function render()
  if drawing then again = true return end
  drawing = true
  repeat
    again = false
    for _, s in ipairs(screens) do
      local res = s:show(scene_for(s.spec))
      if not res.ok then
        weave.log("螢幕 " .. s.node .. " 拒絕了場景：", res.error)
      end
    end
  until not again
  drawing = false
end

temp:on("value", function(v) state.temp = v render() end)
if humidity then humidity:on("value", function(v) state.humidity = v render() end) end
if buttons then
  for _, b in ipairs(buttons) do
    b:on("event", function(ev)
      if ev == "click" then
        state.page = state.page % #PAGES + 1
        render()
      end
    end)
  end
end

render()    -- 先畫一次（還沒有數值時顯示 --）
