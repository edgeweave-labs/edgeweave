#include "board_keys.hpp"

#include "driver/gpio.h"
#include "driver/rtc_io.h"
#include "e1002_logic.h"
#include "e1002_pins.h"
#include "esp_sleep.h"
#include "esp_timer.h"

namespace board {
namespace {

constexpr gpio_num_t kPins[kKeyCount] = {static_cast<gpio_num_t>(E1002_PIN_KEY0), static_cast<gpio_num_t>(E1002_PIN_KEY1),
                                         static_cast<gpio_num_t>(E1002_PIN_KEY2)};

e1002_key g_key[kKeyCount];
bool g_ready = false;  // keys_init 做過了才取樣

struct Event {
  int key;
  int code;
};
// 一次整頁刷新約 20 秒，期間連按幾下（每下 down／up／click 三個事件）都要留住：夠放 16 下。
constexpr int kQueue = 48;
Event g_q[kQueue];
int g_head = 0, g_count = 0;

uint32_t now_ms() { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

void push(int key, int code) {
  if (g_count == kQueue) {
    return;  // 滿了就丟新的：事件是盡力而為
  }
  g_q[(g_head + g_count) % kQueue] = {key, code};
  ++g_count;
}

}  // namespace

void keys_init() {
  // 深睡前 keys_arm_wake 把這幾個腳交給 RTC 域（要靠它的上拉）；醒來後先還給數位 GPIO，再照一般輸入設定。
  for (int i = 0; i < kKeyCount; ++i) {
    rtc_gpio_hold_dis(kPins[i]);
    rtc_gpio_deinit(kPins[i]);
    e1002_key_init(&g_key[i]);
  }
  gpio_config_t c = {};
  c.mode = GPIO_MODE_INPUT;
  c.pull_up_en = GPIO_PULLUP_ENABLE;
  c.pull_down_en = GPIO_PULLDOWN_DISABLE;
  c.intr_type = GPIO_INTR_DISABLE;  // 輪詢；喚醒走 ext1
  c.pin_bit_mask = (1ULL << E1002_PIN_BOOT);
  for (int i = 0; i < kKeyCount; ++i) {
    c.pin_bit_mask |= 1ULL << kPins[i];
  }
  gpio_config(&c);
  g_ready = true;
}

void keys_sample() {
  if (!g_ready) {
    return;
  }
  const uint32_t t = now_ms();
  for (int i = 0; i < kKeyCount; ++i) {
    uint8_t ev[3];
    const int n = e1002_key_step(&g_key[i], gpio_get_level(kPins[i]) == 0, t, ev);
    for (int k = 0; k < n; ++k) {
      push(i, ev[k]);
    }
  }
}

bool keys_poll(int *key, int *code) {
  keys_sample();
  if (g_count == 0) {
    return false;
  }
  *key = g_q[g_head].key;
  *code = g_q[g_head].code;
  g_head = (g_head + 1) % kQueue;
  --g_count;
  return true;
}

uint64_t keys_arm_wake() {
  uint64_t mask = 0;
  for (int i = 0; i < kKeyCount; ++i) {
    rtc_gpio_init(kPins[i]);
    rtc_gpio_set_direction(kPins[i], RTC_GPIO_MODE_INPUT_ONLY);
    rtc_gpio_pullup_en(kPins[i]);
    rtc_gpio_pulldown_dis(kPins[i]);
    mask |= 1ULL << kPins[i];
  }
  return mask;
}

int keys_wake_index() {
  if (esp_sleep_get_wakeup_cause() != ESP_SLEEP_WAKEUP_EXT1) {
    return -1;
  }
  const uint64_t st = esp_sleep_get_ext1_wakeup_status();
  for (int i = 0; i < kKeyCount; ++i) {
    if (st & (1ULL << kPins[i])) {
      // 叫醒的那一顆如果現在還按著：核心會補發這一次的 down／up／click，所以放開時不要再報一次。
      if (gpio_get_level(kPins[i]) == 0) {
        e1002_key_prime_woken(&g_key[i], now_ms());
      }
      return i;
    }
  }
  return -1;
}

bool boot_pressed() { return gpio_get_level(static_cast<gpio_num_t>(E1002_PIN_BOOT)) == 0; }

}  // namespace board
