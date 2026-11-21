// TCA9554 驅動：照 owner repo 的 components/board_lcd349/expander.c（Component Manager 的 espressif/esp_io_expander_tca9554）。
#include "board_expander.hpp"

#include "board_i2c.hpp"
#include "driver/gpio.h"
#include "esp_bit_defs.h"
#include "esp_io_expander_tca9554.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

namespace board {
namespace {

constexpr const char *kTag = "exio";
esp_io_expander_handle_t g_expander = nullptr;

}  // namespace

bool expander_init() {
  if (g_expander != nullptr) {
    return true;
  }
  i2c_master_bus_handle_t bus = system_bus();
  if (bus == nullptr) {
    ESP_LOGE(kTag, "i2c_init() must succeed first");
    return false;
  }
  esp_io_expander_handle_t expander = nullptr;
  esp_err_t err = esp_io_expander_new_i2c_tca9554(bus, ESP_IO_EXPANDER_I2C_TCA9554_ADDRESS_000, &expander);
  if (err != ESP_OK) {
    ESP_LOGE(kTag, "tca9554 not found: %s", esp_err_to_name(err));
    return false;
  }

  // 只驅動 owner 的韌體驅動的兩條線：TOUCH_INT 輸入，BL_EN 和 LCD_RST 輸出。
  // NS_MODE（EXIO7）是喇叭功放的使能，這塊板子的 Touch Bar 不出聲，一律不驅動；SYS_EN 由 app_main 另外接手。
  // 遮罩裡不要加線，除非 owner 的 repo 也這樣做。
  const uint32_t output_mask = static_cast<uint32_t>(BIT64(kExioBlEn) | BIT64(kExioLcdRst));
  err = esp_io_expander_set_dir(expander, static_cast<uint32_t>(BIT64(kExioTouchInt)), IO_EXPANDER_INPUT);
  if (err == ESP_OK) {
    err = esp_io_expander_set_dir(expander, output_mask, IO_EXPANDER_OUTPUT);
  }
  // 背光關、面板不在重置中：owner repo 的起始狀態。背光要等面板完全起來之後才由 display_on 打開。
  if (err == ESP_OK) {
    err = esp_io_expander_set_level(expander, static_cast<uint32_t>(BIT64(kExioBlEn)), 0);
  }
  if (err == ESP_OK) {
    err = esp_io_expander_set_level(expander, static_cast<uint32_t>(BIT64(kExioLcdRst)), 1);
  }
  if (err != ESP_OK) {
    ESP_LOGE(kTag, "tca9554 setup failed: %s", esp_err_to_name(err));
    esp_io_expander_del(expander);
    return false;
  }
  g_expander = expander;
  ESP_LOGI(kTag, "tca9554 ready (outputs: BL_EN=EXIO%d LCD_RST=EXIO%d, input: TOUCH_INT=EXIO%d)", kExioBlEn, kExioLcdRst,
           kExioTouchInt);
  return true;
}

bool expander_ready() { return g_expander != nullptr; }

bool expander_set(int bit, bool level) {
  if (g_expander == nullptr) {
    return false;
  }
  return esp_io_expander_set_level(g_expander, static_cast<uint32_t>(BIT64(bit)), level ? 1 : 0) == ESP_OK;
}

bool expander_read_inputs(uint32_t *bits) {
  if (g_expander == nullptr) {
    return false;
  }
  uint32_t level = 0;
  if (esp_io_expander_get_level(g_expander, 0xff, &level) != ESP_OK) {  // 讀輸入暫存器：INT 在這之後才放開
    return false;
  }
  if (bits != nullptr) {
    *bits = level;
  }
  return true;
}

bool exio_int_clear(int tries, uint32_t *bits) {
  if (g_expander == nullptr) {
    return false;
  }
  const gpio_num_t pin = static_cast<gpio_num_t>(kExioIntGpio);
  gpio_config_t cfg = {};
  cfg.mode = GPIO_MODE_INPUT;
  cfg.pin_bit_mask = 1ULL << kExioIntGpio;
  cfg.pull_up_en = GPIO_PULLUP_ENABLE;  // INT 是開汲極：板上沒有外部上拉的話靠這個回高
  cfg.pull_down_en = GPIO_PULLDOWN_DISABLE;
  cfg.intr_type = GPIO_INTR_DISABLE;
  if (gpio_config(&cfg) != ESP_OK) {
    return false;
  }
  for (int i = 0; i < tries; ++i) {
    if (!expander_read_inputs(bits)) {
      return false;
    }
    vTaskDelay(pdMS_TO_TICKS(2));
    if (gpio_get_level(pin) != 0) {
      return true;
    }
  }
  ESP_LOGW(kTag, "tca9554 INT (GPIO%d) still low after %d reads: touch wake is not armed", kExioIntGpio, tries);
  return false;
}

bool expander_set_output(int bit) {
  if (g_expander == nullptr) {
    return false;
  }
  return esp_io_expander_set_dir(g_expander, static_cast<uint32_t>(BIT64(bit)), IO_EXPANDER_OUTPUT) == ESP_OK;
}

}  // namespace board
