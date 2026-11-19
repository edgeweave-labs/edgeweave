// 背光驅動，說明與極性見 include/board_backlight.hpp，出處見 SOURCE.md「2026-11-19 背光」。
// LEDC 參數照 aiken esp32-s3-touch-lcd-3.49 的 lcd_bl_pwm_bsp.c：LOW_SPEED、8 bit、50 kHz、RC_FAST 時脈、TIMER_3、CHANNEL_1。
// 專案裡沒有別的 LEDC 使用者（2026-11-19 grep 過），所以這組 timer／channel 不會撞。
#include "board_backlight.hpp"

#include "driver/gpio.h"
#include "driver/ledc.h"
#include "esp_log.h"

namespace board {
namespace {

constexpr const char *kTag = "backlight";
constexpr ledc_mode_t kMode = LEDC_LOW_SPEED_MODE;
constexpr ledc_timer_t kTimer = LEDC_TIMER_3;
constexpr ledc_channel_t kChannel = LEDC_CHANNEL_1;
constexpr uint32_t kFreqHz = 50 * 1000;

bool g_ready = false;

void set_duty(uint32_t duty) {
  if (!g_ready) {
    return;
  }
  ledc_set_duty(kMode, kChannel, duty);
  ledc_update_duty(kMode, kChannel);
}

}  // namespace

bool backlight_init() {
  // 從深睡醒來：睡前鎖在高電位的 hold 要先放開，LEDC 才推得動這支腳（沒睡過時是 no-op）。
  gpio_hold_dis(kBacklightGpio);
  gpio_deep_sleep_hold_dis();

  ledc_timer_config_t timer = {};
  timer.speed_mode = kMode;
  timer.duty_resolution = LEDC_TIMER_8_BIT;
  timer.timer_num = kTimer;
  timer.freq_hz = kFreqHz;
  timer.clk_cfg = LEDC_USE_RC_FAST_CLK;
  if (ledc_timer_config(&timer) != ESP_OK) {
    ESP_LOGE(kTag, "ledc timer config failed");
    return false;
  }
  ledc_channel_config_t ch = {};
  ch.gpio_num = kBacklightGpio;
  ch.speed_mode = kMode;
  ch.channel = kChannel;
  ch.timer_sel = kTimer;
  ch.duty = kBacklightDutyOn;  // 一開始就全亮：開機不要閃黑
  ch.hpoint = 0;
  if (ledc_channel_config(&ch) != ESP_OK) {
    ESP_LOGE(kTag, "ledc channel config failed");
    return false;
  }
  g_ready = true;
  return true;
}

void backlight_on() { set_duty(kBacklightDutyOn); }

void backlight_off() { set_duty(kBacklightDutyOff); }

void backlight_hold_for_sleep() {
  backlight_off();
  if (g_ready) {
    // duty 255／256 還有一格低電位；睡前讓腳位真正停在高電位（idle_level 1）再鎖，才是整段睡眠都全暗。
    ledc_stop(kMode, kChannel, 1);
  } else {
    gpio_set_direction(kBacklightGpio, GPIO_MODE_OUTPUT);
    gpio_set_level(kBacklightGpio, 1);
  }
  gpio_hold_en(kBacklightGpio);
  gpio_deep_sleep_hold_en();
}

}  // namespace board
