// 按鍵與輸入任務。原廠用 iot_button（BOOT、POWER 另有待機／關機的產品邏輯）與 TCA9555 輪詢（IOExpander 的 20 ms 快取）；
// 這裡的去彈跳（30 ms）、長按（800 ms）、click／up／down 語意是 EdgeWeave 的（和 e1002 同一套規則），不是原廠 iot_button 的時間。
// 輸入任務每 10 ms 一次（原廠 touch_feed 的週期）：BOOT、音量鍵、觸控；顯示刷新阻塞節點主迴圈時事件照常進佇列，刷完由 node_core 取。
#include "board_keys.hpp"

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

struct Event {
  int key, code;
};

QueueHandle_t g_q = nullptr;
ml_key g_key[ML_KEY_COUNT];  // 只有 ML_KEYIDX_VOL_UP、VOL_DOWN、SIDE 由這裡取樣；虛擬鍵的由 board_touch 餵

uint32_t now_ms() { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

void step_key(int idx, bool pressed, uint32_t t) {
  uint8_t ev[3];
  const int n = ml_key_step(&g_key[idx], pressed, t, ev);
  for (int i = 0; i < n; ++i) {
    key_push(idx, ev[i]);
  }
}

void input_task(void *) {
  for (;;) {
    const uint32_t t = now_ms();
    step_key(ML_KEYIDX_SIDE, boot_pressed(), t);
    uint16_t in = 0xFFFF;
    if (tca_read(&in)) {  // 讀不到（沒有擴充器、或讀失敗且從沒成功）就當沒按（高＝未按）
      step_key(ML_KEYIDX_VOL_UP, (in & ML_EXP_VOL_UP) == 0, t);
      step_key(ML_KEYIDX_VOL_DOWN, (in & ML_EXP_VOL_DOWN) == 0, t);
    }
    touch_step(t);
    vTaskDelay(pdMS_TO_TICKS(kPeriodMs));
  }
}

}  // namespace

bool keys_init() {
  for (int i = 0; i < ML_KEY_COUNT; ++i) {
    ml_key_init(&g_key[i]);
  }
  gpio_config_t c = {};
  c.pin_bit_mask = 1ULL << ML_PIN_BOOT;
  c.mode = GPIO_MODE_INPUT;
  c.pull_up_en = GPIO_PULLUP_ENABLE;
  c.pull_down_en = GPIO_PULLDOWN_DISABLE;
  c.intr_type = GPIO_INTR_DISABLE;  // 輪詢
  gpio_config(&c);
  g_q = xQueueCreate(kQueueDepth, sizeof(Event));
  if (g_q == nullptr) {
    ESP_LOGW(kTag, "key queue alloc failed; keys disabled");
    return false;
  }
  if (xTaskCreate(input_task, "input", 4096, nullptr, 5, nullptr) != pdPASS) {
    ESP_LOGW(kTag, "input task not started; keys and touch disabled");
    return false;
  }
  ESP_LOGI(kTag, "keys ready: BOOT=GPIO%d VOL-=P0.7 VOL+=P1.0%s", ML_PIN_BOOT, touch_present() ? ", virtual keys via touch" : ", no touch");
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

bool boot_pressed() { return gpio_get_level(static_cast<gpio_num_t>(ML_PIN_BOOT)) == 0; }

}  // namespace board
