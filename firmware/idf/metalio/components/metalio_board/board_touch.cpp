// CST816S 觸控。流程照原廠 metalio_touch.c＋Espressif esp_lcd_touch_cst816s 1.1.x：probe 200 ms → 建 device（400 kHz）→ 讀 ID 暫存器 0xA7（印「IC id」）；
// 之後每次讀 5 個位元組（暫存器 0x02 起：點數、x 高 4 位元、x 低、y 高 4 位元、y 低）。晶片讀不到、讀失敗都不 abort、不重開機，只是沒有觸控事件。
// 和原廠的差別：原廠每 10 ms 無條件輪詢；這裡改成 INT 下降沿中斷喚醒觸控 task，手指在時才每 10 ms 讀（偏差 5、23）。
#include "board_touch.hpp"

#include <atomic>

#include "board_i2c.hpp"
#include "board_keys.hpp"
#include "driver/gpio.h"
#include "esp_attr.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "metalio_logic.h"
#include "metalio_pins.h"

namespace board {
namespace {

constexpr const char *kTag = "touch";

constexpr uint8_t kRegData = 0x02;   // 元件 DATA_START_REG
constexpr uint8_t kRegId = 0xA7;     // 元件 CHIP_ID_REG
constexpr uint8_t kRegSleep = 0xA5;  // 原廠 metalio_touch_enter_sleep：寫 0x03
constexpr uint32_t kSpeedHz = 400000;  // 原廠 TOUCH_I2C_HZ（「勿用宏默認 100k」）
constexpr int kProbeMs = 200;          // 原廠 metalio_touch_init 的 probe 逾時
constexpr int kReadTimeoutMs = 50;     // 原廠沒有逾時（面板 IO 預設）；這裡 50 ms，見 SOURCE.md
constexpr int kQueueDepth = 32;
constexpr int kActivePeriodMs = 10;    // 手指在時的讀取週期＝原廠 kTouchFeedPeriodMs
constexpr int kIdleWaitMs = 1000;      // 等中斷的上限：逾時就保險讀一次（INT 的實際行為還沒在真機驗過，見「還沒在真機驗過」）
constexpr uint32_t kSwallowMaxMs = 3000;

struct Event {
  int kind, x, y;
};

i2c_master_dev_handle_t g_dev = nullptr;
bool g_present = false;
bool g_asleep = false;       // 已寫 0xA5＝0x03（關機）：不再讀
QueueHandle_t g_q = nullptr;
TaskHandle_t g_task = nullptr;
ml_ts g_ts;
ml_key g_vk[3];  // home、prev、next（索引同 ML_KEYIDX_*）
unsigned g_read_fail = 0;
int64_t g_fail_log_us = 0;
std::atomic<uint32_t> g_last_act_ms{0};
std::atomic<bool> g_swallow{false};
std::atomic<uint32_t> g_swallow_since_ms{0};

uint32_t now_ms() { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

void IRAM_ATTR touch_isr(void *) {
  g_last_act_ms.store(static_cast<uint32_t>(esp_timer_get_time() / 1000), std::memory_order_relaxed);
  BaseType_t woken = pdFALSE;
  if (g_task != nullptr) {
    vTaskNotifyGiveFromISR(g_task, &woken);
  }
  if (woken == pdTRUE) {
    portYIELD_FROM_ISR();
  }
}

bool read_point(bool *contact, int *x, int *y) {
  uint8_t reg = kRegData;
  uint8_t b[5] = {0};
  esp_err_t e = ESP_FAIL;
  for (unsigned attempt = 1;; ++attempt) {   // 逾時重試一次（偏差 21）：flash 寫入期間的單次逾時不當成一次漏讀
    e = i2c_txrx(g_dev, &reg, 1, b, sizeof(b), kReadTimeoutMs);
    if (e == ESP_OK || !ml_i2c_should_retry(e == ESP_ERR_TIMEOUT, attempt)) {
      break;
    }
  }
  if (e != ESP_OK) {
    if (e == ESP_ERR_TIMEOUT) {
      i2c_note(e);  // 逾時才算匯流排出問題（晶片自己睡著時回 NACK 不算）
    }
    ++g_read_fail;
    const int64_t now = esp_timer_get_time();
    if (g_fail_log_us == 0 || (now - g_fail_log_us) / 1000 >= 5000) {
      g_fail_log_us = now;
      ESP_LOGW(kTag, "touch read failed: %s (%u so far)", esp_err_to_name(e), g_read_fail);
    }
    return false;
  }
  i2c_note(ESP_OK);
  const unsigned num = b[0] > 1 ? 1u : b[0];  // 元件 POINT_NUM_MAX＝1
  *contact = num > 0;
  *x = ((b[1] & 0x0F) << 8) | b[2];
  *y = ((b[3] & 0x0F) << 8) | b[4];
  return true;
}

void push_event(const ml_ts_event &ev) {
  if (g_q == nullptr) {
    return;
  }
  const Event e = {ev.kind, ev.x, ev.y};
  xQueueSend(g_q, &e, 0);  // 滿了就丟新的：觸控事件是盡力而為
}

// 餵一次取樣：分類、虛擬鍵狀態機、屏內事件流。回傳「還有東西在進行」（手指在、或還在等放開的去彈跳）。
bool feed(bool contact, int x, int y, uint32_t t) {
  int sx = 0, sy = 0;
  const int cls = contact ? ml_touch_classify(x, y, &sx, &sy) : ML_TOUCH_NONE;
  bool busy = contact;
  // 蓋板虛擬鍵（y≥800）不是觸控事件：進按鍵的狀態機；屏內才送觸控事件流
  for (int k = ML_KEYIDX_HOME; k <= ML_KEYIDX_NEXT; ++k) {
    uint8_t ev[3];
    const int n = ml_key_step(&g_vk[k], ml_key_index_of(cls) == k, t, ev);
    for (int i = 0; i < n; ++i) {
      key_push(k, ev[i]);
    }
    busy = busy || g_vk[k].stable || g_vk[k].cand;
  }
  ml_ts_event out;
  if (ml_ts_step(&g_ts, cls == ML_TOUCH_SCREEN, sx, sy, t, &out)) {
    push_event(out);
  }
  return busy || g_ts.active || g_ts.tap_pending;
}

void touch_task(void *) {
  bool active = false;
  for (;;) {
    if (active) {
      vTaskDelay(pdMS_TO_TICKS(kActivePeriodMs));
    } else {
      ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(kIdleWaitMs));   // 等中斷；逾時（1 秒）就保險讀一次
    }
    if (g_asleep) {
      active = false;
      continue;
    }
    const uint32_t t = now_ms();
    bool contact = false;
    int x = 0, y = 0;
    if (!read_point(&contact, &x, &y)) {
      contact = false;  // 讀失敗當沒有接觸（原廠 count＝0）
    }
    if (contact) {
      g_last_act_ms.store(t, std::memory_order_relaxed);
    }
    if (g_swallow.load(std::memory_order_acquire)) {
      // 叫醒的那一下：不送給 app，到手指放開為止（或逾時）
      const bool timed_out = (t - g_swallow_since_ms.load(std::memory_order_relaxed)) >= kSwallowMaxMs;
      if (contact && !timed_out) {
        active = true;
        continue;
      }
      g_swallow.store(false, std::memory_order_release);
      if (contact) {
        active = feed(contact, x, y, t);   // 逾時還在接觸：從現在起照常送
      } else {
        active = false;
      }
      continue;
    }
    active = feed(contact, x, y, t);
  }
}

}  // namespace

bool touch_init() {
  i2c_master_bus_handle_t bus = i2c_bus();
  if (bus == nullptr) {
    ESP_LOGW(kTag, "no I2C bus; touch disabled");
    return false;
  }
  ml_ts_init(&g_ts);
  for (int i = 0; i < 3; ++i) {
    ml_key_init(&g_vk[i]);
  }
  const esp_err_t probe = i2c_master_probe(bus, ML_I2C_ADDR_CST816S, kProbeMs);
  if (probe != ESP_OK) {
    ESP_LOGW(kTag, "CST816S not found on I2C (0x%02x): %s; touch disabled, the node keeps running", ML_I2C_ADDR_CST816S, esp_err_to_name(probe));
    return false;
  }
  i2c_device_config_t cfg = {};
  cfg.dev_addr_length = I2C_ADDR_BIT_LEN_7;
  cfg.device_address = ML_I2C_ADDR_CST816S;
  cfg.scl_speed_hz = kSpeedHz;
  if (i2c_master_bus_add_device(bus, &cfg, &g_dev) != ESP_OK) {
    g_dev = nullptr;
    ESP_LOGW(kTag, "CST816S device create failed; touch disabled");
    return false;
  }
  uint8_t id = 0;
  const uint8_t reg = kRegId;
  const esp_err_t e = i2c_master_transmit_receive(g_dev, &reg, 1, &id, 1, kReadTimeoutMs);
  if (e != ESP_OK) {
    ESP_LOGW(kTag, "CST816S ID read failed (%s); touch disabled", esp_err_to_name(e));
    i2c_master_bus_rm_device(g_dev);
    g_dev = nullptr;
    return false;
  }
  ESP_LOGI(kTag, "IC id: %u", static_cast<unsigned>(id));  // 原廠 log 同一行（實機是 0）
  g_q = xQueueCreate(kQueueDepth, sizeof(Event));
  if (g_q == nullptr) {
    ESP_LOGW(kTag, "touch queue alloc failed; touch disabled");
    return false;
  }
  if (xTaskCreate(touch_task, "touch", 3072, nullptr, 5, &g_task) != pdPASS) {
    ESP_LOGW(kTag, "touch task not started; touch disabled");
    g_task = nullptr;
    return false;
  }
  // INT 腳上拉（原廠同樣設上拉），下降沿中斷。gpio_install_isr_service 已裝過會回 ESP_ERR_INVALID_STATE，不是錯誤。
  gpio_config_t int_cfg = {};
  int_cfg.pin_bit_mask = 1ULL << ML_PIN_TOUCH_INT;
  int_cfg.mode = GPIO_MODE_INPUT;
  int_cfg.pull_up_en = GPIO_PULLUP_ENABLE;
  int_cfg.intr_type = GPIO_INTR_NEGEDGE;
  gpio_config(&int_cfg);
  const esp_err_t svc = gpio_install_isr_service(0);
  if (svc != ESP_OK && svc != ESP_ERR_INVALID_STATE) {
    ESP_LOGW(kTag, "gpio isr service failed: %s; touch falls back to the %d ms safety read only", esp_err_to_name(svc), kIdleWaitMs);
  } else if (gpio_isr_handler_add(static_cast<gpio_num_t>(ML_PIN_TOUCH_INT), touch_isr, nullptr) != ESP_OK) {
    ESP_LOGW(kTag, "touch INT handler add failed; touch falls back to the %d ms safety read only", kIdleWaitMs);
  }
  g_present = true;
  ESP_LOGI(kTag, "CST816S ready (SDA=%d SCL=%d INT=%d falling-edge interrupt) native 480x800", ML_PIN_I2C_SDA, ML_PIN_I2C_SCL, ML_PIN_TOUCH_INT);
  return true;
}

bool touch_present() { return g_present; }

bool touch_poll(int *kind, int *x, int *y) {
  Event e;
  if (g_q == nullptr || xQueueReceive(g_q, &e, 0) != pdTRUE) {
    return false;
  }
  *kind = e.kind;
  *x = e.x;
  *y = e.y;
  return true;
}

bool touch_int_low() { return gpio_get_level(static_cast<gpio_num_t>(ML_PIN_TOUCH_INT)) == 0; }

uint32_t touch_last_activity_ms() { return g_last_act_ms.load(std::memory_order_relaxed); }

void touch_before_sleep() {
  if (!g_present) {
    return;
  }
  gpio_intr_disable(static_cast<gpio_num_t>(ML_PIN_TOUCH_INT));
}

void touch_after_wake(bool swallow) {
  if (!g_present) {
    return;
  }
  gpio_wakeup_disable(static_cast<gpio_num_t>(ML_PIN_TOUCH_INT));
  gpio_set_intr_type(static_cast<gpio_num_t>(ML_PIN_TOUCH_INT), GPIO_INTR_NEGEDGE);   // gpio_wakeup_enable 把它改成低電位，這裡改回下降沿
  if (swallow) {
    g_swallow_since_ms.store(now_ms(), std::memory_order_relaxed);
    g_swallow.store(true, std::memory_order_release);
    g_last_act_ms.store(now_ms(), std::memory_order_relaxed);
  }
  gpio_intr_enable(static_cast<gpio_num_t>(ML_PIN_TOUCH_INT));
  if (g_task != nullptr) {
    xTaskNotifyGive(g_task);   // 手指可能還壓著（INT 沒有新的下降沿）：讓 task 讀一次
  }
}

int touch_enter_sleep() {
  if (!g_present || g_dev == nullptr) {
    return -1;
  }
  gpio_intr_disable(static_cast<gpio_num_t>(ML_PIN_TOUCH_INT));
  const uint8_t cmd[2] = {kRegSleep, 0x03};
  esp_err_t e = ESP_FAIL;
  for (unsigned attempt = 1;; ++attempt) {
    e = i2c_tx(g_dev, cmd, sizeof(cmd), kReadTimeoutMs);
    if (e == ESP_OK || !ml_i2c_should_retry(e == ESP_ERR_TIMEOUT, attempt)) {
      break;
    }
  }
  g_asleep = true;   // 不管寫成功沒有：關機流程不再讀它
  ESP_LOGI(kTag, "touch sleep A5=03: %s", esp_err_to_name(e));
  return e == ESP_OK ? 0 : -1;
}

}  // namespace board
