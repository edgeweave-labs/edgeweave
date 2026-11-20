#pragma once
// 觸控：AXS15231B 內建觸控，I2C（SDA=GPIO17、SCL=GPIO18，位址 0x3B），用 esp_lcd_touch 輪詢（不接中斷腳）。
// 回傳場景座標（已經照 display 的旋轉對回 640×172）。
namespace board {

bool touch_init();
// kind：1 tap、2 down、3 move、4 up（和契約 TouchKind 同順序）。沒事件回 false。每次接觸依序是 down、0 或多個 move（節流）、
// up，位移小又短的接觸 up 之後另有一個 tap（規則見 touch_stream.h）。
// swallowed（可為 nullptr）：回 true 的事件是被吃掉的那次接觸的 up，只給喚醒判斷用，不可以交給 app。
bool touch_poll(int *kind, int *x, int *y, bool *swallowed = nullptr);
// 把進行中的接觸吃掉（待命中叫醒這一輪的那一次接觸）：它之後的 move、tap 都不報，up 帶 swallowed 報出。
void touch_swallow_contact();

}  // namespace board
