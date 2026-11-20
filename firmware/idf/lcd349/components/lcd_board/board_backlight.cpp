// 背光：說明、腳位、出處與撤回紀錄見 include/board_backlight.hpp 與 SOURCE.md。
// PWM 照 [V2] waveshareteam/ESP32-S3-Touch-LCD-3.49-V2@1c157e6 ESP-IDF/09_LVGL_V8_Test lcd_bl_pwm_bsp.c：
//   lcd_bl_pwm_bsp_init（低速模式、LEDC_TIMER_3／LEDC_CHANNEL_1、8 bit、50 kHz、LEDC_SLOW_CLK_RC_FAST＝C++ 裡寫 LEDC_USE_RC_FAST_CLK、hpoint 0）與
//   setUpduty（ledc_set_duty + ledc_update_duty）；duty 的換算是 lcd_bl_pwm_bsp.h 的 (0xff - x)。
// 開機先拉低 GPIO42 一次：同 [V2] ESP-IDF/11_FactoryProgram/main/main.cpp 的 example_lcd_pwm_off_early。
// BL_EN 的亮滅：同 11_FactoryProgram 的 example_lcd_backlight_set。
#include "board_backlight.hpp"

#include "board_expander.hpp"
#include "driver/ledc.h"
#include "esp_attr.h"
#include "esp_log.h"

namespace board {
namespace {

constexpr const char *kTag = "backlight";
constexpr ledc_timer_t kTimer = LEDC_TIMER_3;       // [V2] lcd_bl_pwm_bsp.c
constexpr ledc_channel_t kChannel = LEDC_CHANNEL_1;  // [V2] lcd_bl_pwm_bsp.c
bool g_idle_done = false;
bool g_pwm_ready = false;

// 0＝RTC 內容無效（冷開機）。深睡醒來沿用；重開機後 RTC 內容不可信時，下面讀的時候範圍外一律當 100。
RTC_DATA_ATTR int g_level = 0;

int current_level() { return (g_level >= kLevelMin && g_level <= kLevelMax) ? g_level : kLevelMax; }

bool apply_duty() {
  if (!g_pwm_ready) {
    return true;  // 還沒起來：backlight_init 會用記住的值
  }
  const uint32_t duty = backlight_duty(current_level());
  if (ledc_set_duty(LEDC_LOW_SPEED_MODE, kChannel, duty) != ESP_OK || ledc_update_duty(LEDC_LOW_SPEED_MODE, kChannel) != ESP_OK) {
    ESP_LOGE(kTag, "ledc duty %u failed", static_cast<unsigned>(duty));
    return false;
  }
  return true;
}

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

  // 交給 LEDC：低電位有效，duty 0（level 100）恆為低＝最亮，和上面拉低的狀態一致。
  ledc_timer_config_t timer = {};
  timer.speed_mode = LEDC_LOW_SPEED_MODE;
  timer.duty_resolution = LEDC_TIMER_8_BIT;
  timer.timer_num = kTimer;
  timer.freq_hz = kPwmHz;
  timer.clk_cfg = LEDC_USE_RC_FAST_CLK;  // [V2] 的 LEDC_SLOW_CLK_RC_FAST（C 裡可以混用列舉；C++ 要用 ledc_clk_cfg_t 的同一個時脈源名）
  ledc_channel_config_t ch = {};
  ch.gpio_num = kBacklightPinGpio;
  ch.speed_mode = LEDC_LOW_SPEED_MODE;
  ch.channel = kChannel;
  ch.intr_type = LEDC_INTR_DISABLE;
  ch.timer_sel = kTimer;
  ch.duty = backlight_duty(current_level());
  ch.hpoint = 0;
  if (ledc_timer_config(&timer) != ESP_OK || ledc_channel_config(&ch) != ESP_OK) {
    ESP_LOGE(kTag, "ledc config failed: backlight stays at full brightness (gpio%d low)", static_cast<int>(kBacklightPinGpio));
    return false;
  }
  g_pwm_ready = true;
  ESP_LOGI(kTag, "gpio%d ledc pwm %u Hz 8 bit active-low, level %d (duty %u); BL_EN switches on/off", static_cast<int>(kBacklightPinGpio),
           static_cast<unsigned>(kPwmHz), current_level(), static_cast<unsigned>(backlight_duty(current_level())));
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

bool backlight_set_level(int level) {
  if (level < kLevelMin || level > kLevelMax) {
    return false;
  }
  g_level = level;
  ESP_LOGI(kTag, "level %d", level);
  return apply_duty();
}

int backlight_level() { return current_level(); }

}  // namespace board
