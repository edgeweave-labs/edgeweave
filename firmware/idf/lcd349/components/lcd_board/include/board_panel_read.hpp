#pragma once
// 面板讀回診斷：用 QSPI 讀 AXS15231B 的 RDDID(04h)／RDDST(09h)／RDDPM(0Ah)／RDDMADCTL(0Bh)／RDDCOLMOD(0Ch) 並印 log。
// QSPI 寫入沒有回應訊號，「draw 不報錯」不代表面板活著；讀回是唯一不用肉眼就能確認面板有沒有收到 SLPOUT／DISPON 的辦法。
// 讀取時序、指令格式與出處見 board_panel_read.cpp 與 SOURCE.md。log 一律以 "panel-read stage=<階段> " 開頭。
#include "esp_lcd_panel_io.h"

namespace board {

// io 必須是低速面板 IO（資料手冊 §5.4.4：讀取時脈週期至少 150 ns，≈6.6 MHz；寫入用的 40 MHz 讀不到東西）。
// 印三行：raw（原始位元組）、decode（RDDPM 等位元解讀）、verdict（awake／asleep／no-response）。
// 回傳 true＝晶片有回應（位元組不是全 0x00 也不是全 0xFF）。
bool panel_readback(esp_lcd_panel_io_handle_t io, const char *stage);

}  // namespace board
