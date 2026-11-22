#include "board_outputs.hpp"

#include "driver/gpio.h"
#include "driver/ledc.h"
#include "e1002_pins.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

namespace board {
namespace {

constexpr gpio_num_t kLed = static_cast<gpio_num_t>(E1002_PIN_LED);
constexpr ledc_mode_t kMode = LEDC_LOW_SPEED_MODE;
constexpr ledc_timer_t kTimer = LEDC_TIMER_0;
constexpr ledc_channel_t kChannel = LEDC_CHANNEL_0;
constexpr ledc_timer_bit_t kBits = LEDC_TIMER_10_BIT;
bool g_buzzer_ready = false;

}  // namespace

void outputs_init() {
  gpio_config_t c = {};
  c.mode = GPIO_MODE_OUTPUT;
  c.pin_bit_mask = 1ULL << kLed;
  gpio_config(&c);
  gpio_set_level(kLed, 1);  // 低有效：先熄
}

void led_set(bool on) { gpio_set_level(kLed, on ? 0 : 1); }

void tone_play(uint32_t hz, uint32_t ms) {
  ledc_timer_config_t t = {};
  t.speed_mode = kMode;
  t.timer_num = kTimer;
  t.duty_resolution = kBits;
  t.freq_hz = hz;
  t.clk_cfg = LEDC_AUTO_CLK;
  if (ledc_timer_config(&t) != ESP_OK) {
    return;
  }
  if (!g_buzzer_ready) {
    ledc_channel_config_t ch = {};
    ch.gpio_num = E1002_PIN_BUZZER;
    ch.speed_mode = kMode;
    ch.channel = kChannel;
    ch.timer_sel = kTimer;
    ch.duty = 0;
    ch.hpoint = 0;
    if (ledc_channel_config(&ch) != ESP_OK) {
      return;
    }
    g_buzzer_ready = true;
  }
  ledc_set_duty(kMode, kChannel, 1u << (kBits - 1));  // 50%
  ledc_update_duty(kMode, kChannel);
  vTaskDelay(pdMS_TO_TICKS(ms));
  ledc_stop(kMode, kChannel, 0);  // 停下來並把腳留在低電位（NPN 截止＝不響）
}

}  // namespace board
