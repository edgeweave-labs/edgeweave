// 電池時鐘：PCF8563（I2C 0x51）。存的是**本地時間**（原廠 pcf8563.cc：SyncSystemToRtc 用 localtime_r、ApplyRtcToSystem 用 mktime），
// 年份限 2000–2099。開機時把 RTC 的時間設進系統時間是 clock_main 的事（照原廠 MetalioPeriph_InitPcf8563），這一層只讀寫晶片。
#pragma once

#include <ctime>

namespace board {

// 建 device（probe 100 ms、400 kHz）並清 CTRL1 的 STOP（保證振盪器在跑）。晶片讀不到回 false，之後讀寫都回 -1。要在 power_init 之後呼叫。
bool rtc_init();
bool rtc_present();

// 讀目前時間（本地）。0＝讀到而且時間可信；1＝讀到但 VL 位元為 1（晶片曾斷電、時間不可信，內容只是晶片裡現有的值）；-1＝讀不到或內容不是合法的日期。
int rtc_get(struct tm *out);
// 寫入時間（本地）。0＝成功（寫秒暫存器同時清掉 VL）；-1＝失敗或年份不在 2000–2099。
int rtc_set(const struct tm *in);

}  // namespace board
