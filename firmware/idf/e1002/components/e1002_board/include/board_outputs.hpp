// 綠色 LED（GPIO6，低電位才亮）與蜂鳴器（GPIO45，LEDC PWM 推 NPN，高電位＝響）。
#pragma once

#include <cstdint>

namespace board {

void outputs_init();
void led_set(bool on);
// 在蜂鳴器上響 hz 赫茲 ms 毫秒（阻塞到結束）。範圍由呼叫端（核心）檢查過。
void tone_play(uint32_t hz, uint32_t ms);

}  // namespace board
