// 深睡前後的腳位處理。深睡會讓所有 GPIO 隔離：不鎖住的話 RST 會漂、LED 會亮、VBAT／SD 電源開關會亂跳。
#pragma once

namespace board {

// 開機最前面：放開上一次深睡鎖住的腳（先設好暫存的值再放，避免放開瞬間腳位跳變）。
void power_init();

// 睡前：把這些腳鎖在安全電位（RST 高＝面板維持睡眠、CS 高、LED 熄、VBAT_EN 低＝量測電路斷電、SD_EN 低＝SD 卡斷電）。
void power_hold_through_sleep();

}  // namespace board
