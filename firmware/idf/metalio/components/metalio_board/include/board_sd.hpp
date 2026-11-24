// microSD（SDMMC 1 位元）。腳位 CLK 38、CMD 40、D0 39、DAT3 46（metalio_pins.h）；DAT3 在 power_init 已經設成輸入＋上拉保持高（防卡進 SPI 模式）。
// 原廠掛載的做法與差異見 SOURCE.md 偏差 58。
#pragma once

namespace board {

// 把 SD 卡掛到 mount_point（FAT，VFS）。卡不在、格式不認得、掛不上都只記 log 回 false（開機照常，app 只是少了 SD 那一邊）；
// 不格式化（卡是使用者的）。只在開機時呼叫一次：這塊板子沒有卡偵測腳，插拔要重開機才認。
bool sd_mount(const char *mount_point);

}  // namespace board
