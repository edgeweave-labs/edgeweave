// TCA9555 16 位元 IO 擴充器（位址 0x20）。流程沿用原廠 IOExpander.hpp 的 beginImpl（等 20 ms、最多 10 次嘗試、每次失敗後等 30×i ms 並重設匯流排、
// 先 probe 100 ms 再建 device）與 Espressif esp_io_expander_tca95xx_16bit 2.x 的暫存器流程（輸出 0x02／0x03、方向 0x06／0x07、輸入 0x00／0x01、400 kHz）。
// 不用那兩個元件，因為：要控制第一個寫入（輸出鎖存先於方向，USB_MUX_SEL 一開始就是高），並且每次操作都要有逾時。
#pragma once

#include <cstdint>

#include "driver/i2c_master.h"

namespace board {

// 建 device、寫輸出鎖存（out_init）再寫方向（dir_init；位元＝1 是輸入）。成功回 true；晶片讀不到（probe 失敗到上限）回 false，之後所有操作都是 no-op。
// 第一個寫入一定是輸出鎖存，所以呼叫端只要在 out_init 設好 USB_MUX_SEL 就能保證它一開始就是高。
bool tca_begin(i2c_master_bus_handle_t bus, uint16_t out_init, uint16_t dir_init);
bool tca_ready();

// 把 mask 內的輸出位元設成 high／low（讀改寫快取的輸出鎖存）。失敗回 false（已記錄、已通知匯流排恢復計數）。
bool tca_set(uint16_t mask, bool high);

// 讀輸入暫存器（16 位元）。結果快取 kTcaCacheMs；讀失敗時 kTcaBackoffMs 內不再讀，沿用上次成功的值（原廠 readInputCached）。從沒成功過回 false。
bool tca_read(uint16_t *inputs);
// 同上，但這一次一定真的讀硬體（略過快取與失敗冷卻）：light sleep 前後用，讓 INT 放開。
bool tca_read_fresh(uint16_t *inputs);

// 重新送一次輸出鎖存與方向（I2C 恢復或懷疑晶片重置之後用）。
bool tca_rewrite();

}  // namespace board
