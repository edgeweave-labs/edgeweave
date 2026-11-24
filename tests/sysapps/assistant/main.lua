-- 測試用的假個人助理：側上鍵打開它時留一行 log、畫一個方塊。
local weave = require "weave"
local screen = weave.need("screen")
weave.log("assistant opened")
screen:show({ background = "white", elements = { { kind = "rect", x = 20, y = 20, w = 100, h = 60, color = "black", filled = true } } })
