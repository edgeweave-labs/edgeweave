"""weave.forecast（runtime/lua/forecast.lua）：預報整理成版面要的字串。純函式：日期、星期、今天起的幾天、高低溫、雨量、低電量。"""
import unittest

from tests.test_runtime import RuntimeCase

# 2026-11-23（週一）的預報（weather.get_forecasts daily 的格式）
SCRIPT = r'''
local weave = require "weave"
local F = weave.forecast
local function out(...) local t = {} for i = 1, select("#", ...) do t[i] = tostring((select(i, ...))) end weave.log(table.concat(t, "|")) end

local days = {
  { datetime = "2026-11-22T00:00:00+08:00", condition = "sunny", temperature = 27.0, templow = 20.0 },
  { datetime = "2026-11-23T00:00:00+08:00", condition = "partlycloudy", temperature = 26.4, templow = 18.6, precipitation = 0.0 },
  { datetime = "2026-11-24T00:00:00+08:00", condition = "rainy", temperature = 20.4, templow = 16.1, precipitation = 4.1 },
  { datetime = "2026-11-25T00:00:00+08:00", condition = "cloudy", temperature = 19, templow = 16 },
  { datetime = "2026-11-26T00:00:00+08:00", condition = "partlycloudy", temperature = 22, templow = 17 },
  { datetime = "2026-11-27T00:00:00+08:00", condition = "weird-thing", temperature = -3.5, templow = -8 },
}
-- 2026-11-23 06:30 +08:00 = 2026-11-22 22:30 UTC：UTC 還是 22 號，本地已經是 23 號
local today = F.today(1795386600, 480)
out("today", F.date_text(today, true), F.weekday_text(today, true), F.date_text(today, false), F.weekday_text(today, false))
local list = F.from_today(days, today, 4)
out("n", #list, list[1].cond, list[2].cond, list[4].cond)
for _, d in ipairs(list) do
  out("row", F.day_label(d.day, today, true), F.day_label(d.day, today, false), F.range_text(d.high, d.low), tostring(F.rain_text(d.rain, true)), tostring(F.condition(d.cond, true)))
end
out("rain", tostring(F.rain_text(4.1, true)), tostring(F.rain_text(0.4, true)), tostring(F.rain_text(0.5, true)), F.rain_text(12.6, false))
out("neg", F.temp_text(-3.5), F.temp_text(-8), F.temp_text(0.4), tostring(F.temp_text("x")))
out("unknown", tostring(F.condition("weird-thing", true)), F.condition("rainy", false))
out("stale", #F.from_today(days, today + 10, 4), #F.from_today({}, today, 4), #F.from_today(nil, today, 4), #F.from_today(days, nil, 4))
out("nodata", #F.from_today({ days[3], days[4] }, today, 4))            -- 沒有今天的預報：不拿明天充數
out("batt", tostring(F.battery_low(19.9)), tostring(F.battery_low(20)), tostring(F.battery_low(nil)), F.battery_text(15.4, true), F.battery_text(15.4, false))
out("day", tostring(F.day_of("2026-11-23T00:00:00+08:00") == today), tostring(F.day_of("garbage")), tostring(F.today(nil, 0)))
out("sig", F.signature("a", nil, "c", nil, "e"), F.signature("a", nil, "c", nil, "f"), F.signature())
-- 真的 HA 給的是 UTC：每天本地中午 12:00 ＝ 04:00+00:00；本地 +08:00。換算成本地日期，不能直接看前 10 個字
local real = { { datetime = "2026-11-22T16:00:00+00:00", condition = "sunny" },     -- 本地 11-23 00:00（UTC 的日期還是 22 號）
               { datetime = "2026-11-23T16:00:00+00:00", condition = "rainy", temperature = 19.5, templow = 15.8, precipitation = 4.1 },
               { datetime = "2026-11-24T16:00:00+00:00", condition = "cloudy" } }
local noon = { { datetime = "2026-11-23T04:00:00+00:00", condition = "partlycloudy" }, { datetime = "2026-11-24T04:00:00+00:00", condition = "rainy" } }   -- 本地中午（host 的 HA 真的這樣給）
local l = F.from_today(real, today, 3, 480)
out("noon", #F.from_today(noon, today, 3, 480), F.from_today(noon, today, 3, 480)[2].cond)
out("utc", #l, l[1].cond, l[2].cond, tostring(F.day_of("2026-11-22T16:00:00+00:00", 480) == today), tostring(F.day_of("2026-11-23T20:00:00Z", 480) - today),
    tostring(F.day_of("2026-11-23T00:00:00+08:00", 480) == today), tostring(F.day_of("2026-11-23T23:30:00-05:00", 480) - today), tostring(F.day_of("2026-11-23", 480) == today))
out("wd", F.weekday_text(F.day_of("2026-11-29"), true), F.weekday_text(F.day_of("2026-11-28"), true), F.weekday_text(F.day_of("2024-02-29"), false), F.date_text(F.day_of("2024-02-29"), true))
'''


class ForecastLuaTests(RuntimeCase):
    def test_dates_weekdays_rows_rain_battery(self):
        r = self.rt(SCRIPT)
        o = r.logs(17)
        self.assertEqual(o[0], "today|11月23日|星期一|11/23|MON")
        self.assertEqual(o[1], "n|4|partlycloudy|rainy|partlycloudy")                              # 昨天的預報丟掉，從今天起四天
        self.assertEqual(o[2], "row|今天|TODAY|26°/19°|nil|多雲")                                    # 26.4→26、18.6→19
        self.assertEqual(o[3], "row|明天|TOMORROW|20°/16°|降雨 4 mm|雨")
        self.assertEqual(o[4], "row|週三|WED|19°/16°|nil|陰")
        self.assertEqual(o[5], "row|週四|THU|22°/17°|nil|多雲")
        self.assertEqual(o[6], "rain|降雨 4 mm|nil|降雨 1 mm|RAIN 13 mm")                         # 0.5 毫米才算有雨
        self.assertEqual(o[7], "neg|-3°|-8°|0°|nil")
        self.assertEqual(o[8], "unknown|nil|RAIN")
        self.assertEqual(o[9], "stale|0|0|0|0")
        self.assertEqual(o[10], "nodata|0")
        self.assertEqual(o[11], "batt|true|false|false|電量 15%|BATT 15%")
        self.assertEqual(o[12], "day|true|nil|nil")
        self.assertEqual(o[13], "sig|a|nil|c|nil|e|a|nil|c|nil|f|")                                 # nil 在中間也算（雨量沒有、電量有的時候簽名要變）
        self.assertEqual(o[14], "noon|2|rainy")
        self.assertEqual(o[15], "utc|3|sunny|rainy|true|1|true|1|true")                            # 11-22 16:00Z ＝ 本地 11-23；有時區的換算、只有日期的照字面
        self.assertEqual(o[16], "wd|星期日|星期六|THU|2月29日")                                   # 閏日、週日


if __name__ == "__main__":
    unittest.main()
