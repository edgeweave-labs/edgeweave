// 觸控：CST816S（I2C 0x15，400 kHz，原生直向 480×800）＋蓋板三顆虛擬鍵（y≥800）。晶片讀不到就不當機、不登記觸控（touch_present() 為 false）。
// 資料由 board_keys 的輸入任務每 10 ms 驅動 touch_step（原廠 touch_feed 的 10 ms 週期）；touch_poll 取出整理好的事件。
#pragma once

#include <cstdint>

namespace board {

// probe 200 ms、建 device、讀一次 ID（原廠 CST816S: IC id）。成功回 true；讀不到回 false（不當機）。要在 power_init（觸控重置）之後呼叫。
bool touch_init();
bool touch_present();

// 輸入任務呼叫：讀晶片、分類、餵事件流與虛擬鍵狀態機。
void touch_step(uint32_t now_ms);

// 取一個屏內觸控事件：kind 1 tap、2 down、3 move、4 up（和契約 TouchKind 同順序）。座標是直向 480×800 的場景座標（晶片原生座標，不鏡射）。
bool touch_poll(int *kind, int *x, int *y);

}  // namespace board
