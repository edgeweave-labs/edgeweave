// 觸控：CST816S（I2C 0x15，400 kHz，原生直向 480×800）＋蓋板三顆虛擬鍵（y≥800）。晶片讀不到就不當機、不登記觸控（touch_present() 為 false）。
// 讀取由中斷驅動（SOURCE.md 偏差 5、23）：GPIO1（INT）下降沿 → 通知觸控 task → 讀暫存器 0x02 的 5 byte；手指還在就每 10 ms 讀一次（原廠 touch_feed 的週期）直到放開，再回去等中斷。
// touch_poll 取出整理好的事件。
#pragma once

#include <cstdint>

namespace board {

// probe 200 ms、建 device、讀一次 ID（原廠 CST816S: IC id）、掛 INT 中斷並啟動觸控 task。成功回 true；讀不到回 false（不當機）。要在 power_init（觸控重置）之後、keys_init 之前呼叫。
bool touch_init();
bool touch_present();

// 取一個屏內觸控事件：kind 1 tap、2 down、3 move、4 up（和契約 TouchKind 同順序）。座標是直向 480×800 的場景座標（晶片原生座標，不鏡射）。
bool touch_poll(int *kind, int *x, int *y);

// INT 腳現在是不是低電位（light sleep 前判斷「卡住的中斷」、醒來後判斷是不是它叫醒的）。
bool touch_int_low();
// 最近一次中斷或接觸的時間（毫秒，單調時鐘）；從沒有過是 0。
uint32_t touch_last_activity_ms();

// light sleep 前後：睡前關 GPIO1 的邊緣中斷（睡眠期間它是「低電位叫醒」腳，兩種模式不能同時用）；醒來後恢復下降沿並叫觸控 task 讀一次。
// user_wake＝1：人叫醒的（觸控、按鍵）：記成輸入活動，並立刻開始追蹤（每 10 ms 讀，到最後一次中斷或接觸之後 150 ms）；叫醒的那一下接觸照常成為觸控事件，
// 沒有「吃掉」：待機頁的滑桿判斷（ew_swipe）靠它的點。user_wake＝0（計時器叫醒）只恢復中斷。
void touch_before_sleep();
void touch_after_wake(bool user_wake);

// 關機前讓觸控晶片睡（寫 0xA5＝0x03，原廠 BeginPowerOffLocked 的第一件事）。之後不再讀它。
int touch_enter_sleep();

}  // namespace board
