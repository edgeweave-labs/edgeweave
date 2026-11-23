// CST816S 觸控。流程照原廠 metalio_touch.c＋Espressif esp_lcd_touch_cst816s 1.1.x：probe 200 ms → 建 device（400 kHz）→ 讀 ID 暫存器 0xA7（印「IC id」）；
// 之後每次讀 5 個位元組（暫存器 0x02 起：點數、x 高 4 位元、x 低、y 高 4 位元、y 低）。晶片讀不到、讀失敗都不 abort、不重開機，只是沒有觸控事件。
#include "board_touch.hpp"

#include "board_i2c.hpp"
#include "board_keys.hpp"
#include "driver/gpio.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "metalio_logic.h"
#include "metalio_pins.h"

namespace board {
namespace {

constexpr const char *kTag = "touch";

constexpr uint8_t kRegData = 0x02;   // 元件 DATA_START_REG
constexpr uint8_t kRegId = 0xA7;     // 元件 CHIP_ID_REG
constexpr uint32_t kSpeedHz = 400000;  // 原廠 TOUCH_I2C_HZ（「勿用宏默認 100k」）
constexpr int kProbeMs = 200;          // 原廠 metalio_touch_init 的 probe 逾時
constexpr int kReadTimeoutMs = 50;     // 原廠沒有逾時（面板 IO 預設）；這裡 50 ms，見 SOURCE.md
constexpr int kQueueDepth = 32;

struct Event {
  int kind, x, y;
};

i2c_master_dev_handle_t g_dev = nullptr;
bool g_present = false;
QueueHandle_t g_q = nullptr;
ml_ts g_ts;
ml_key g_vk[3];  // home、prev、next（索引同 ML_KEYIDX_*）
unsigned g_read_fail = 0;
int64_t g_fail_log_us = 0;

bool read_point(bool *contact, int *x, int *y) {
  uint8_t reg = kRegData;
  uint8_t b[5] = {0};
  const esp_err_t e = i2c_master_transmit_receive(g_dev, &reg, 1, b, sizeof(b), kReadTimeoutMs);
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
  // 原廠：INT 腳上拉（不用中斷，輪詢）
  gpio_config_t int_cfg = {};
  int_cfg.pin_bit_mask = 1ULL << ML_PIN_TOUCH_INT;
  int_cfg.mode = GPIO_MODE_INPUT;
  int_cfg.pull_up_en = GPIO_PULLUP_ENABLE;
  int_cfg.intr_type = GPIO_INTR_DISABLE;
  gpio_config(&int_cfg);
  g_q = xQueueCreate(kQueueDepth, sizeof(Event));
  if (g_q == nullptr) {
    ESP_LOGW(kTag, "touch queue alloc failed; touch disabled");
    return false;
  }
  g_present = true;
  ESP_LOGI(kTag, "CST816S ready (SDA=%d SCL=%d INT=%d) native 480x800, polled", ML_PIN_I2C_SDA, ML_PIN_I2C_SCL, ML_PIN_TOUCH_INT);
  return true;
}

bool touch_present() { return g_present; }

void touch_step(uint32_t now_ms) {
  if (!g_present) {
    return;
  }
  bool contact = false;
  int x = 0, y = 0;
  if (!read_point(&contact, &x, &y)) {
    contact = false;  // 讀失敗當沒有接觸（原廠 count＝0）
  }
  int sx = 0, sy = 0;
  const int cls = contact ? ml_touch_classify(x, y, &sx, &sy) : ML_TOUCH_NONE;
  // 蓋板虛擬鍵（y≥800）不是觸控事件：進按鍵的狀態機；屏內才送觸控事件流
  for (int k = ML_KEYIDX_HOME; k <= ML_KEYIDX_NEXT; ++k) {
    uint8_t ev[3];
    const int n = ml_key_step(&g_vk[k], ml_key_index_of(cls) == k, now_ms, ev);
    for (int i = 0; i < n; ++i) {
      key_push(k, ev[i]);
    }
  }
  ml_ts_event out;
  if (ml_ts_step(&g_ts, cls == ML_TOUCH_SCREEN, sx, sy, now_ms, &out)) {
    push_event(out);
  }
}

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

}  // namespace board
