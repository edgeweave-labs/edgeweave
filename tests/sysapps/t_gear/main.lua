local weave = require "weave"
local ui = weave.ui.new(weave.need("screen"), weave.need("text"))
local rect = weave.need("chrome"):get().rect
ui:text(rect.x + 20, rect.y + 20, "內容", 28)
ui:flush()
