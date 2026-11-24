// 按鍵與輸入任務。原廠用 iot_button（BOOT、POWER 另有待機／關機的產品邏輯）與 TCA9555 輪詢（IOExpander 的 20 ms 快取）；
// 這裡的去彈跳（30 ms）、長按（800 ms）、click／up／down 語意是 EdgeWeave 的（和 e1002 同一套規則），不是原廠 iot_button 的時間。
// 電源鍵（GPIO3）用同一個狀態機但長按是 3000 ms（原廠 kPowerLongPressMs），事件走另一條佇列（sys_key_poll），不進 node_core。
// 輸入任務每 10 ms 一次（原廠 touch_feed 的週期）：BOOT、電源鍵、音量鍵；觸控由 board_touch 自己的任務（INT 中斷）驅動。
#include "board_keys.hpp"

#include <atomic>

#include "board_touch.hpp"
#include "driver/gpio.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "metalio_logic.h"
#include "metalio_pins.h"
#include "tca9555.hpp"

namespace board {
namespace {

constexpr const char *kTag = "keys";
constexpr int kPeriodMs = 10;      // 原廠 kTouchFeedPeriodMs
constexpr int kQueueDepth = 48;    // 夠放連按十幾下（每下 down／up／click 三個事件）
constexpr int kSysQueueDepth = 8;
constexpr uint32_t kSwallowMaxMs = 3000;   // 叫醒時按著的鍵最多吃這麼久（鍵卡住也不會讓它永遠失效）

struct Event {
  int key, code;
};

QueueHandle_t g_q = nullptr;
QueueHandle_t g_sysq = nullptr;
ml_key g_key[ML_KEY_COUNT];  // 只有 ML_KEYIDX_VOL_UP、VOL_DOWN、SIDE 由這裡取樣；虛擬鍵的由 board_touch 餵
ml_pwrkey g_pwr;
std::atomic<uint32_t> g_last_act_ms{0};
// light sleep 醒來之後由 power 任務設、輸入任務取走（不用鎖：各自只寫自己的一半）
std::atomic<uint32_t> g_swallow_mask{0};        // bit＝ML_KEYIDX_*：醒來當下按著的鍵
std::atomic<uint32_t> g_swallow_since_ms{0};
std::atomic<int> g_pwr_wake{-1};                // -1 沒有；0／1＝醒來時電源鍵放開／按著

uint32_t now_ms() { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

void step_key(int idx, bool pressed, uint32_t t) {
  const uint32_t bit = 1u << idx;
  if ((g_swallow_mask.load(std::memory_order_acquire) & bit) != 0) {
    // 叫醒的那一下：放開之前當作沒按（也不會產生 down）；逾時就照常
    if (pressed && (t - g_swallow_since_ms.load(std::memory_order_relaxed)) < kSwallowMaxMs) {
      pressed = false;
    } else {
      g_swallow_mask.fetch_and(~bit, std::memory_order_acq_rel);
    }
  }
  uint8_t ev[3];
  const int n = ml_key_step(&g_key[idx], pressed, t, ev);
  if (n > 0 || pressed) {
    g_last_act_ms.store(t, std::memory_order_relaxed);
  }
  for (int i = 0; i < n; ++i) {
    key_push(idx, ev[i]);
  }
}

void step_power(bool pressed, uint32_t t) {
  const int wake = g_pwr_wake.exchange(-1, std::memory_order_acq_rel);
  if (wake >= 0) {
    ml_pwrkey_wake(&g_pwr, wake);
  }
  uint8_t ev[3];
  const int n = ml_pwrkey_step(&g_pwr, pressed, t, ev);
  if (pressed) {
    g_last_act_ms.store(t, std::memory_order_relaxed);   // 按著電源鍵也是使用者在動（包含開機時按著的那一次：不然剛開機就被算成閒置很久）
  }
  for (int i = 0; i < n; ++i) {
    const Event e = {KEY_POWER, ev[i]};
    if (g_sysq != nullptr) {
      xQueueSend(g_sysq, &e, 0);   // 滿了就丟新的：系統每 250 ms 就會取
    }
  }
}

void input_task(void *) {
  for (;;) {
    const uint32_t t = now_ms();
    step_key(ML_KEYIDX_SIDE, boot_pressed(), t);
    step_power(power_key_down(), t);
    uint16_t in = 0xFFFF;
    if (tca_read(&in)) {  // 讀不到（沒有擴充器、或讀失敗且從沒成功）就當沒按（高＝未按）
      step_key(ML_KEYIDX_VOL_UP, (in & ML_EXP_VOL_UP) == 0, t);
      step_key(ML_KEYIDX_VOL_DOWN, (in & ML_EXP_VOL_DOWN) == 0, t);
    }
    vTaskDelay(pdMS_TO_TICKS(kPeriodMs));
  }
}

}  // namespace

bool keys_init() {
  for (int i = 0; i < ML_KEY_COUNT; ++i) {
    ml_key_init(&g_key[i]);
  }
  gpio_config_t c = {};
  c.pin_bit_mask = (1ULL << ML_PIN_BOOT) | (1ULL << ML_PIN_POWER);
  c.mode = GPIO_MODE_INPUT;
  c.pull_up_en = GPIO_PULLUP_ENABLE;   // 原廠 iot_button：disable_pull＝false、active_level＝0（BOOT、POWER 都是）；GPIO3 是 strapping 腳，只讀不驅動
  c.pull_down_en = GPIO_PULLDOWN_DISABLE;
  c.intr_type = GPIO_INTR_DISABLE;  // 輪詢
  gpio_config(&c);
  const bool held = power_key_down();
  ml_pwrkey_init(&g_pwr, held);
  if (held) {
    ESP_LOGW(kTag, "POWER held at boot (GPIO%d): ignored until released", ML_PIN_POWER);   // 原廠同一句：POWER held at button init, suppress until release
  }
  g_last_act_ms.store(now_ms(), std::memory_order_relaxed);
  g_q = xQueueCreate(kQueueDepth, sizeof(Event));
  g_sysq = xQueueCreate(kSysQueueDepth, sizeof(Event));
  if (g_q == nullptr || g_sysq == nullptr) {
    ESP_LOGW(kTag, "key queue alloc failed; keys disabled");
    return false;
  }
  if (xTaskCreate(input_task, "input", 4096, nullptr, 5, nullptr) != pdPASS) {
    ESP_LOGW(kTag, "input task not started; keys disabled");
    return false;
  }
  ESP_LOGI(kTag, "keys ready: BOOT=GPIO%d POWER=GPIO%d (system only) VOL-=P0.7 VOL+=P1.0%s", ML_PIN_BOOT, ML_PIN_POWER, touch_present() ? ", virtual keys via touch" : ", no touch");
  return true;
}

void key_push(int key_index, int code) {
  if (g_q == nullptr || key_index < 0 || key_index >= ML_KEY_COUNT) {
    return;
  }
  const Event e = {key_index, code};
  xQueueSend(g_q, &e, 0);  // 滿了就丟新的：事件是盡力而為
}

bool keys_poll(int *key, int *code) {
  Event e;
  if (g_q == nullptr || xQueueReceive(g_q, &e, 0) != pdTRUE) {
    return false;
  }
  *key = e.key;
  *code = e.code;
  return true;
}

bool sys_key_poll(int *key, int *code) {
  Event e;
  if (g_sysq == nullptr || xQueueReceive(g_sysq, &e, 0) != pdTRUE) {
    return false;
  }
  *key = e.key;
  *code = e.code;
  return true;
}

bool boot_pressed() { return gpio_get_level(static_cast<gpio_num_t>(ML_PIN_BOOT)) == 0; }

bool power_key_down() { return gpio_get_level(static_cast<gpio_num_t>(ML_PIN_POWER)) == 0; }

uint32_t input_last_activity_ms() {
  const uint32_t k = g_last_act_ms.load(std::memory_order_relaxed);
  const uint32_t t = touch_last_activity_ms();
  return t != 0 && static_cast<int32_t>(t - k) > 0 ? t : k;
}

void input_after_wake(bool swallow_touch) {
  const uint32_t t = now_ms();
  uint32_t mask = 0;
  if (boot_pressed()) {
    mask |= 1u << ML_KEYIDX_SIDE;
  }
  uint16_t in = 0xFFFF;
  if (tca_read_fresh(&in)) {
    if ((in & ML_EXP_VOL_UP) == 0) {
      mask |= 1u << ML_KEYIDX_VOL_UP;
    }
    if ((in & ML_EXP_VOL_DOWN) == 0) {
      mask |= 1u << ML_KEYIDX_VOL_DOWN;
    }
  }
  g_swallow_since_ms.store(t, std::memory_order_relaxed);
  g_swallow_mask.store(mask, std::memory_order_release);
  g_pwr_wake.store(power_key_down() ? 1 : 0, std::memory_order_release);
  g_last_act_ms.store(t, std::memory_order_relaxed);
  touch_after_wake(swallow_touch);   // 按鍵叫醒都先假設手指可能還壓著：觸控 task 讀一次，沒有接觸就立刻解除，不會吃掉之後的觸控；只有觸控叫醒時不吃（見 board_keys.hpp）
}

}  // namespace board
