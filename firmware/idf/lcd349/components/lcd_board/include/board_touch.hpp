#pragma once
// 觸控：AXS15231B 內建觸控，I2C（SDA=GPIO17、SCL=GPIO18，位址 0x3B），用 esp_lcd_touch 輪詢（不接中斷腳）。
// 回傳場景座標（已經照 display 的旋轉對回 640×172）。讀到一次 tap/down/move/up 就回 1。
namespace board {

bool touch_init();
// kind：1 tap、2 down、3 move、4 up（和契約 TouchKind 同順序）。沒事件回 false。
bool touch_poll(int *kind, int *x, int *y);

}  // namespace board
