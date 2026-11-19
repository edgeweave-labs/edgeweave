// 背光：說明、腳位與撤回紀錄見 include/board_backlight.hpp 與 SOURCE.md。
// 做法同 V2 官方 11_FactoryProgram 的 example_lcd_pwm_off_early（GPIO42 一次）與 example_lcd_backlight_set（BL_EN on/off）。
#include "board_backlight.hpp"

#include "board_expander.hpp"
#include "esp_log.h"

namespace board {
namespace {

constexpr const char *kTag = "backlight";
bool g_idle_done = false;

}  // namespace

bool backlight_init() {
  if (g_idle_done) {
    return true;
  }
  // 先把輸出暫存器設成低再開輸出，開輸出的瞬間不會掉到高。
  gpio_set_level(kBacklightPinGpio, 0);
  gpio_config_t cfg = {};
  cfg.intr_type = GPIO_INTR_DISABLE;
  cfg.mode = GPIO_MODE_OUTPUT;
  cfg.pin_bit_mask = 1ULL << kBacklightPinGpio;
  cfg.pull_down_en = GPIO_PULLDOWN_ENABLE;
  cfg.pull_up_en = GPIO_PULLUP_DISABLE;
  if (gpio_config(&cfg) != ESP_OK) {
    ESP_LOGE(kTag, "gpio%d config failed", static_cast<int>(kBacklightPinGpio));
    return false;
  }
  gpio_set_level(kBacklightPinGpio, 0);
  g_idle_done = true;
  ESP_LOGI(kTag, "gpio%d held low (output, pull-down); brightness is BL_EN on/off only", static_cast<int>(kBacklightPinGpio));
  return true;
}

bool backlight_on() {
  const bool ok = expander_set(kExioBlEn, true);
  if (!ok) {
    ESP_LOGE(kTag, "BL_EN on failed");
  }
  return ok;
}

bool backlight_off() {
  const bool ok = expander_set(kExioBlEn, false);
  if (!ok) {
    ESP_LOGE(kTag, "BL_EN off failed");
  }
  return ok;
}

}  // namespace board
