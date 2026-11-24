// 按鍵：蓋板虛擬鍵（home、prev、next；來自觸控分類）、音量鍵（TCA9555 P1.0／P0.7，低有效）、側鍵（BOOT，GPIO0，低有效）。
// 這三類事件交給 node_core：1 down、2 up、3 click、4 long（和 node_core 的 poll_key 同數字），按鍵索引用 metalio_logic.h 的 ML_KEYIDX_*（固定順序，不隨宣告變）。
// 電源鍵（GPIO3）是系統專用的另一條路（sys_key_poll）：永遠不會從 keys_poll 出來，所以 node_core 與 app 看不到它。
#pragma once

#include <cstdint>

namespace board {

// 設定 GPIO0、GPIO3、建事件佇列並啟動輸入任務（每 10 ms 取樣：BOOT、電源鍵、音量鍵）。呼叫之前要先 power_init／touch_init。
// 開機當下電源鍵已經按著（從關機狀態按著鍵開機）：按著的那一次完全忽略到放開為止，放開那一下也不算（原廠 metalio_buttons.cc:67,115-121）。
bool keys_init();

// 虛擬鍵的狀態機由 board_touch 驅動，事件經這裡進佇列。
void key_push(int key_index, int code);

// 取出佇列最前面的一個事件。有事件回 true，key＝ML_KEYIDX_*、code＝1 down、2 up、3 click、4 long。
bool keys_poll(int *key, int *code);

bool boot_pressed();

// ---- 系統鍵（只交給系統，不交給 node_core）
enum SysKey { KEY_POWER = 1 };
// 短按＝click（3）；按住 3000 ms 在到達的那一刻發 long（4），不等放開（原廠 power_policy.h:23 kPowerLongPressMs、power_policy_standby_lp.cc:48-63）；down／up（1／2）也會給。
bool sys_key_poll(int *key, int *code);
// 電源鍵現在是不是按著（直接讀 GPIO3，不經去彈跳）。
bool power_key_down();

// ---- 輸入活動（閒置計時用）
// 最近一次任何輸入（觸控、任何一顆鍵含電源鍵）的時間，毫秒、單調時鐘；開機時是開機那一刻。
uint32_t input_last_activity_ms();

// 被輸入（任何 GPIO 喚醒源）叫醒之後呼叫（計時器叫醒不要呼叫：那不是使用者在動）：把「叫醒的那一下」吃掉——醒來當下還按著的鍵，放開之前不送給 node_core；
// 電源鍵的那次按壓不產生 click（long 照常，待機中長按照樣關機）；手指還壓著的觸控同樣放開之前不送（最多 3 秒）；同時把這一刻記成輸入活動。
// swallow_touch＝false：只有觸控叫醒時用——待機頁要拖滑桿才解鎖，叫醒的那一下接觸就是滑動的起點，不能吃掉（第一個 down 可能已經遺失，系統層以第一個 move 為起點）。
void input_after_wake(bool swallow_touch = true);

}  // namespace board
