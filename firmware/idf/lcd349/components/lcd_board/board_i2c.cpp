// 開機 I2C 診斷（掃描、逐階段探測）。只讀，不寫任何裝置；結束後釋放匯流排，觸控再照正式設定建自己的。
#include "board_i2c.hpp"

#include "driver/gpio.h"
#include "driver/i2c_master.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "i2c_scan_fmt.h"

namespace board {
namespace {

constexpr const char *kTag = "i2c";
constexpr int kProbeTimeoutMs = 10;
constexpr int kStuckAfterTimeouts = 4;  // 一個 NACK 都沒見過、連續逾時這麼多次＝匯流排卡住，不用掃完 112 個位址
constexpr uint8_t kTca9554 = 0x20;
i2c_master_bus_handle_t g_system_bus = nullptr;

bool open_bus(int sda, int scl, i2c_master_bus_handle_t *bus) {
  i2c_master_bus_config_t cfg = {};
  cfg.i2c_port = -1;  // 自動挑；正式的觸控匯流排之後用 I2C_NUM_0，這裡一定先釋放
  cfg.sda_io_num = static_cast<gpio_num_t>(sda);
  cfg.scl_io_num = static_cast<gpio_num_t>(scl);
  cfg.clk_source = I2C_CLK_SRC_DEFAULT;
  cfg.glitch_ignore_cnt = 7;
  cfg.flags.enable_internal_pullup = true;
  return i2c_new_master_bus(&cfg, bus) == ESP_OK;
}

int idle_level(int pin) { return gpio_get_level(static_cast<gpio_num_t>(pin)); }

// 內部上拉關掉時量兩條線的電位：1＝板上有外部上拉（或對面放開了線）；0＝線被拉低或沒有上拉。
void log_idle_levels(const I2cPair &p) {
  gpio_config_t io = {};
  io.mode = GPIO_MODE_INPUT;
  io.pin_bit_mask = (1ULL << p.sda) | (1ULL << p.scl);
  io.pull_up_en = GPIO_PULLUP_DISABLE;
  io.pull_down_en = GPIO_PULLDOWN_DISABLE;
  gpio_config(&io);
  vTaskDelay(pdMS_TO_TICKS(2));
  ESP_LOGI(kTag, "i2c idle %s sda=%d(%d) scl=%d(%d)  (no internal pull-up; 1 = external pull-up present)", p.name, p.sda,
           idle_level(p.sda), p.scl, idle_level(p.scl));
}

// 只讀 TCA9554 的四個暫存器：INPUT(0) OUTPUT(1) POLARITY(2) CONFIG(3)。輸入暫存器的 bit0 是 TP_INT（EXIO0）的電位。
void dump_tca9554(i2c_master_bus_handle_t bus, const I2cPair &p) {
  i2c_device_config_t dc = {};
  dc.dev_addr_length = I2C_ADDR_BIT_LEN_7;
  dc.device_address = kTca9554;
  dc.scl_speed_hz = 100 * 1000;
  i2c_master_dev_handle_t dev = nullptr;
  if (i2c_master_bus_add_device(bus, &dc, &dev) != ESP_OK) {
    return;
  }
  uint8_t v[4] = {0xFF, 0xFF, 0xFF, 0xFF};
  bool ok = true;
  for (uint8_t r = 0; r < 4 && ok; ++r) {
    ok = i2c_master_transmit_receive(dev, &r, 1, &v[r], 1, 20) == ESP_OK;
  }
  if (ok) {
    ESP_LOGI(kTag, "tca9554 0x20 (sda=%d scl=%d) read-only: input=0x%02x output=0x%02x polarity=0x%02x config=0x%02x  (input bit0 = TP_INT)",
             p.sda, p.scl, v[0], v[1], v[2], v[3]);
  } else {
    ESP_LOGI(kTag, "tca9554 0x20 (sda=%d scl=%d): ack on probe but register read failed", p.sda, p.scl);
  }
  i2c_master_bus_rm_device(dev);
}

// 0x08–0x77 逐一探測。一個 NACK 都沒見過、連續逾時 kStuckAfterTimeouts 次＝匯流排卡住，就不掃完 112 個位址。
void probe_range(i2c_master_bus_handle_t bus, uint8_t *found, int *count, int *timeouts) {
  int nacks = 0;
  for (int a = 0x08; a <= 0x77; ++a) {
    esp_err_t e = i2c_master_probe(bus, static_cast<uint16_t>(a), kProbeTimeoutMs);
    if (e == ESP_OK) {
      found[(*count)++] = static_cast<uint8_t>(a);
    } else if (e == ESP_ERR_TIMEOUT) {
      ++*timeouts;
      if (nacks == 0 && *count == 0 && *timeouts >= kStuckAfterTimeouts) {
        break;
      }
    } else {
      ++nacks;
    }
  }
}

void scan_one(const I2cPair &p) {
  log_idle_levels(p);
  i2c_master_bus_handle_t bus = nullptr;
  if (!open_bus(p.sda, p.scl, &bus)) {
    ESP_LOGI(kTag, "i2c scan sda=%d scl=%d: bus init failed", p.sda, p.scl);
    return;
  }
  uint8_t found[112];
  int count = 0, timeouts = 0;
  probe_range(bus, found, &count, &timeouts);
  char line[160];
  ew_i2c_scan_line(line, sizeof(line), p.sda, p.scl, found, count, timeouts);
  ESP_LOGI(kTag, "%s", line);
  for (int i = 0; i < count; ++i) {
    if (found[i] == kTca9554) {
      dump_tca9554(bus, p);
    }
  }
  i2c_del_master_bus(bus);
}

}  // namespace

bool i2c_init() {
  if (g_system_bus != nullptr) {
    return true;
  }
  // V2 官方 i2c_bsp.c：I2C_NUM_0、SCL=48、SDA=47、glitch 7、內部上拉。
  i2c_master_bus_config_t sys = {};
  sys.i2c_port = I2C_NUM_0;
  sys.sda_io_num = static_cast<gpio_num_t>(kSysSda);
  sys.scl_io_num = static_cast<gpio_num_t>(kSysScl);
  sys.clk_source = I2C_CLK_SRC_DEFAULT;
  sys.glitch_ignore_cnt = 7;
  sys.flags.enable_internal_pullup = true;
  if (i2c_new_master_bus(&sys, &g_system_bus) != ESP_OK) {
    g_system_bus = nullptr;
    ESP_LOGE(kTag, "system i2c bus failed (sda=%d scl=%d)", kSysSda, kSysScl);
    return false;
  }
  ESP_LOGI(kTag, "system i2c bus up on sda=%d scl=%d (I2C_NUM_0)", kSysSda, kSysScl);
  return true;
}

i2c_master_bus_handle_t system_bus() { return g_system_bus; }

void i2c_scan_system() {
  if (g_system_bus == nullptr) {
    return;
  }
  uint8_t found[112];
  int count = 0, timeouts = 0;
  probe_range(g_system_bus, found, &count, &timeouts);
  char line[160];
  ew_i2c_scan_line(line, sizeof(line), kSysSda, kSysScl, found, count, timeouts);
  ESP_LOGI(kTag, "%s", line);
}

void i2c_scan(const I2cPair *pairs, int count) {
  if (pairs == nullptr) {
    return;
  }
  int64_t t0 = esp_timer_get_time();
  for (int i = 0; i < count; ++i) {
    scan_one(pairs[i]);
  }
  ESP_LOGI(kTag, "i2c scan done in %d ms", static_cast<int>((esp_timer_get_time() - t0) / 1000));
}

void i2c_probe_touch(const char *stage, uint32_t wait_ms) {
  i2c_master_bus_handle_t bus = nullptr;
  if (!open_bus(kTouchSda, kTouchScl, &bus)) {
    ESP_LOGI(kTag, "i2c probe stage=%s sda=%d scl=%d 0x%02x: bus init failed", stage, kTouchSda, kTouchScl, kTouchAddr);
    return;
  }
  int64_t t0 = esp_timer_get_time();
  esp_err_t e = ESP_OK;
  for (;;) {
    e = i2c_master_probe(bus, kTouchAddr, kProbeTimeoutMs);
    uint32_t waited = static_cast<uint32_t>((esp_timer_get_time() - t0) / 1000);
    if (e == ESP_OK || waited >= wait_ms) {
      break;
    }
    vTaskDelay(pdMS_TO_TICKS(20));
  }
  uint32_t waited = static_cast<uint32_t>((esp_timer_get_time() - t0) / 1000);
  if (e == ESP_OK) {
    ESP_LOGI(kTag, "i2c probe stage=%s sda=%d scl=%d 0x%02x: ack (after %u ms)", stage, kTouchSda, kTouchScl, kTouchAddr,
             static_cast<unsigned>(waited));
  } else if (e == ESP_ERR_TIMEOUT) {
    ESP_LOGI(kTag, "i2c probe stage=%s sda=%d scl=%d 0x%02x: timeout (bus stuck?)", stage, kTouchSda, kTouchScl, kTouchAddr);
  } else {
    ESP_LOGI(kTag, "i2c probe stage=%s sda=%d scl=%d 0x%02x: nack (waited %u ms)", stage, kTouchSda, kTouchScl, kTouchAddr,
             static_cast<unsigned>(waited));
  }
  i2c_del_master_bus(bus);
}

}  // namespace board
