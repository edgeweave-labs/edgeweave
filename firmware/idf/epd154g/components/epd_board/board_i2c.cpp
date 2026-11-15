// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/board_i2c.cpp).
// Local changes: removed the PCF85063 RTC (rtc_read/rtc_set, the BCD helpers, the 0x51 device) because it needs app::Clock from the product's app_core; only the bus scan and SHTC3 remain.
#include "board_i2c.hpp"

#include "driver/i2c_master.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

namespace board {
namespace {

constexpr const char* kTag = "i2c";
constexpr gpio_num_t kSda = GPIO_NUM_47;
constexpr gpio_num_t kScl = GPIO_NUM_48;
constexpr uint8_t kShtc3Address = 0x70;
constexpr uint32_t kDeviceClockHz = 300000;

// SHTC3 command words.
constexpr uint16_t kShtc3Wakeup = 0x3517;
constexpr uint16_t kShtc3Sleep = 0xB098;
constexpr uint16_t kShtc3MeasureTempFirst = 0x7866;

i2c_master_bus_handle_t g_bus = nullptr;
i2c_master_dev_handle_t g_shtc3 = nullptr;

bool add_device(uint8_t address, i2c_master_dev_handle_t* out) {
  i2c_device_config_t config = {};
  config.dev_addr_length = I2C_ADDR_BIT_LEN_7;
  config.device_address = address;
  config.scl_speed_hz = kDeviceClockHz;
  return i2c_master_bus_add_device(g_bus, &config, out) == ESP_OK;
}

bool send_command(i2c_master_dev_handle_t device, uint16_t command) {
  const uint8_t bytes[2] = {static_cast<uint8_t>(command >> 8),
                            static_cast<uint8_t>(command & 0xFF)};
  return i2c_master_transmit(device, bytes, sizeof(bytes),
                             pdMS_TO_TICKS(1000)) == ESP_OK;
}

// Sensirion CRC-8, polynomial 0x31, init 0xFF.
bool crc_ok(const uint8_t* data, uint8_t length, uint8_t expected) {
  uint8_t crc = 0xFF;
  for (uint8_t byte = 0; byte < length; ++byte) {
    crc ^= data[byte];
    for (int bit = 0; bit < 8; ++bit) {
      crc = (crc & 0x80) ? static_cast<uint8_t>((crc << 1) ^ 0x31)
                         : static_cast<uint8_t>(crc << 1);
    }
  }
  return crc == expected;
}

}  // namespace

bool i2c_init() {
  i2c_master_bus_config_t config = {};
  config.clk_source = I2C_CLK_SRC_DEFAULT;
  config.i2c_port = I2C_NUM_0;
  config.sda_io_num = kSda;
  config.scl_io_num = kScl;
  config.glitch_ignore_cnt = 7;
  config.flags.enable_internal_pullup = true;

  if (i2c_new_master_bus(&config, &g_bus) != ESP_OK) {
    ESP_LOGE(kTag, "bus init failed");
    return false;
  }
  return add_device(kShtc3Address, &g_shtc3);
}

void* i2c_bus_handle() { return g_bus; }

int i2c_scan(uint8_t* found, int capacity) {
  if (g_bus == nullptr) {
    return 0;
  }
  int count = 0;
  for (uint8_t address = 0x08; address < 0x78 && count < capacity; ++address) {
    if (i2c_master_probe(g_bus, address, pdMS_TO_TICKS(50)) == ESP_OK) {
      found[count] = address;
      ++count;
    }
  }
  return count;
}

Shtc3Reading shtc3_read() {
  Shtc3Reading reading;
  if (g_shtc3 == nullptr) {
    return reading;
  }

  if (!send_command(g_shtc3, kShtc3Wakeup)) {
    return reading;
  }
  vTaskDelay(pdMS_TO_TICKS(2));

  if (!send_command(g_shtc3, kShtc3MeasureTempFirst)) {
    return reading;
  }
  // Normal-mode measurement takes ~12 ms; poll-free wait keeps the bus quiet.
  vTaskDelay(pdMS_TO_TICKS(20));

  uint8_t raw[6] = {};
  const bool received = i2c_master_receive(g_shtc3, raw, sizeof(raw),
                                           pdMS_TO_TICKS(1000)) == ESP_OK;
  send_command(g_shtc3, kShtc3Sleep);
  if (!received) {
    return reading;
  }
  if (!crc_ok(&raw[0], 2, raw[2]) || !crc_ok(&raw[3], 2, raw[5])) {
    ESP_LOGW(kTag, "shtc3 crc mismatch");
    return reading;
  }

  const uint16_t raw_temp = static_cast<uint16_t>((raw[0] << 8) | raw[1]);
  const uint16_t raw_humidity = static_cast<uint16_t>((raw[3] << 8) | raw[4]);

  // Datasheet transfer functions. The vendor driver additionally subtracts a
  // bare `- 4` self-heating fudge; that constant is not in the datasheet and
  // has not been validated against a reference thermometer on this unit, so it
  // is deliberately omitted here rather than copied blind. Revisit once the
  // engineering mode has been compared against a known-good thermometer.
  reading.temperature_c = 175.0f * static_cast<float>(raw_temp) / 65536.0f - 45.0f;
  reading.humidity_pct = 100.0f * static_cast<float>(raw_humidity) / 65536.0f;
  reading.ok = true;
  return reading;
}

}  // namespace board
