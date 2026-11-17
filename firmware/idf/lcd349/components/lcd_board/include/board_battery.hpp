#pragma once
// 電池：ADC1_CH3（GPIO4），3:1 分壓（來源見 SOURCE.md）。只報毫伏數；百分比曲線還沒量過，
// p_sensor 的百分比那格回 -1（節點核心會自動跳過，只發 voltage）。
#include <cstdint>

namespace board {

bool battery_init();
uint32_t battery_millivolts();  // 讀不到回 0

}  // namespace board
