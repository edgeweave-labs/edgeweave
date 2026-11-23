// 部分程式改寫自 CloudZao/Metalio-E-INK4@d12f481（Copyright (c) 2026 CloudZao，MIT；授權全文見 LICENSE-CloudZao，來源與差異見 SOURCE.md）。
// PCF8563：暫存器、BCD、VL 位元與原廠 main/boards/common/sensor/pcf8563.cc 相同（讀／寫 7 個位元組、從 0x02 起、年 2000＋yy）；
// 編碼與驗證是 metalio_logic.c 的純函式（主機上測）。每次 I2C 都有逾時，逾時重試一次（SOURCE.md 偏差 21）。
#include "board_rtc.hpp"

#include "board_i2c.hpp"
#include "esp_log.h"
#include "metalio_logic.h"
#include "metalio_pins.h"

namespace board {
namespace {

constexpr const char *kTag = "rtc";
constexpr uint8_t kRegCtrl1 = 0x00;
constexpr uint8_t kRegSeconds = 0x02;
constexpr uint32_t kSpeedHz = 400000;   // 原廠 kI2cSpeedHz（NXP Fast Mode）
constexpr int kTimeoutMs = 100;         // 原廠 kI2cTimeoutMs／kProbeTimeoutMs
constexpr int kProbeMs = 100;

i2c_master_dev_handle_t g_dev = nullptr;

}  // namespace

bool rtc_init() {
  i2c_master_bus_handle_t bus = i2c_bus();
  if (bus == nullptr) {
    return false;
  }
  if (g_dev != nullptr) {
    return true;
  }
  if (i2c_probe_gated(bus, ML_I2C_ADDR_PCF8563, kProbeMs) != ESP_OK) {
    ESP_LOGW(kTag, "PCF8563 @0x%02x did not answer; no battery clock (SNTP and the Hub still work)", ML_I2C_ADDR_PCF8563);
    return false;
  }
  i2c_device_config_t cfg = {};
  cfg.dev_addr_length = I2C_ADDR_BIT_LEN_7;
  cfg.device_address = ML_I2C_ADDR_PCF8563;
  cfg.scl_speed_hz = kSpeedHz;
  if (i2c_master_bus_add_device(bus, &cfg, &g_dev) != ESP_OK) {
    g_dev = nullptr;
    ESP_LOGW(kTag, "PCF8563 device create failed");
    return false;
  }
  const uint8_t ctrl1[2] = {kRegCtrl1, 0x00};   // 原廠：清 STOP，保證振盪器運行
  if (i2c_note(i2c_tx(g_dev, ctrl1, sizeof(ctrl1), kTimeoutMs)) != ESP_OK) {
    ESP_LOGW(kTag, "PCF8563 CTRL1 clear failed");
  }
  ESP_LOGI(kTag, "PCF8563 ready @0x%02x", ML_I2C_ADDR_PCF8563);
  return true;
}

bool rtc_present() { return g_dev != nullptr; }

int rtc_get(struct tm *out) {
  if (g_dev == nullptr || out == nullptr) {
    return -1;
  }
  uint8_t raw[7] = {0};
  const uint8_t reg = kRegSeconds;
  if (i2c_note(i2c_txrx(g_dev, &reg, 1, raw, sizeof(raw), kTimeoutMs)) != ESP_OK) {
    return -1;
  }
  ml_datetime dt;
  const int rc = ml_pcf8563_decode(raw, &dt);
  if (rc < 0) {
    ESP_LOGW(kTag, "PCF8563 returned an impossible date (raw %02x %02x %02x %02x %02x %02x %02x)", raw[0], raw[1], raw[2], raw[3], raw[4], raw[5], raw[6]);
    return -1;
  }
  *out = {};
  out->tm_year = dt.year - 1900;
  out->tm_mon = dt.mon - 1;
  out->tm_mday = dt.day;
  out->tm_wday = dt.wday;
  out->tm_hour = dt.hour;
  out->tm_min = dt.min;
  out->tm_sec = dt.sec;
  out->tm_isdst = -1;
  return rc;   // 0 可信、1 VL
}

int rtc_set(const struct tm *in) {
  if (g_dev == nullptr || in == nullptr) {
    return -1;
  }
  ml_datetime dt;
  dt.year = in->tm_year + 1900;
  dt.mon = in->tm_mon + 1;
  dt.day = in->tm_mday;
  dt.wday = in->tm_wday;
  dt.hour = in->tm_hour;
  dt.min = in->tm_min;
  dt.sec = in->tm_sec;
  uint8_t buf[8];
  buf[0] = kRegSeconds;
  if (ml_pcf8563_encode(&dt, buf + 1) != 0) {
    ESP_LOGW(kTag, "refusing to write a date PCF8563 cannot hold (year %d)", dt.year);
    return -1;
  }
  return i2c_note(i2c_tx(g_dev, buf, sizeof(buf), kTimeoutMs)) == ESP_OK ? 0 : -1;
}

}  // namespace board
