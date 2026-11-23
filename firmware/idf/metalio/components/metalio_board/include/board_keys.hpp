// 按鍵：蓋板虛擬鍵（home、prev、next；來自觸控分類）、音量鍵（TCA9555 P1.0／P0.7，低有效）、側鍵（BOOT，GPIO0，低有效）。POWER（GPIO3）是系統保留，不送給 node_core。
// 事件：1 down、2 up、3 click、4 long（和 node_core 的 poll_key 同數字）。按鍵索引用 metalio_logic.h 的 ML_KEYIDX_*（固定順序，不隨宣告變）。
#pragma once

#include <cstdint>

namespace board {

// 設定 GPIO0、建事件佇列並啟動輸入任務（每 10 ms 取樣：BOOT、音量鍵、觸控）。呼叫之前要先 power_init／touch_init。
bool keys_init();

// 虛擬鍵的狀態機由 board_touch 驅動，事件經這裡進佇列。
void key_push(int key_index, int code);

// 取出佇列最前面的一個事件。有事件回 true，key＝ML_KEYIDX_*、code＝1 down、2 up、3 click、4 long。
bool keys_poll(int *key, int *code);

bool boot_pressed();

}  // namespace board
