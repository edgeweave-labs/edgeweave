// 上電順序、電源腳（TCA9555）、電量計（BQ27220）、充電 IC（CX25601N）、震動馬達、SD 卡 DAT3。
// 順序和時序逐項照抄原廠建構子（metalio_e_ink_4_board.cc、metalio_io_expander.cc），偏差見 SOURCE.md。
#pragma once

#include <cstdint>

namespace board {

// 開機最前面呼叫（app_main 在 ew_compat_init 之後的第一件事）：建 I2C 匯流排、TCA9555（第一個寫入就把 USB_MUX_SEL 設高）、
// 電源腳、觸控重置、震動馬達、BQ27220、CX25601N、SD DAT3 上拉。任何一顆晶片讀不到都只記 log 並繼續；回傳 TCA9555 是否可用。
bool power_init();

// 各周邊有沒有在（power_init／touch_init 之後才有意義）
bool expander_present();
bool gauge_present();
bool charger_present();

// 電池電壓（mV）；讀不到回 0。電量計沒掛上時每 10 秒重試一次（原廠 GetBatteryLevel 的自癒節流）。
uint32_t battery_millivolts();
// 電池電流（mA，正＝充電）；讀不到回 false。
bool battery_current_ma(int16_t *ma);

// 震動馬達（GPIO44，高有效）：短震 ms 毫秒；ms 為 0 用原廠預設 35 ms。非阻塞。
void vibe_pulse(int ms);

}  // namespace board
