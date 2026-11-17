#pragma once
// 背光：V2 板子不需要驅動背光（出廠狀態就是亮的；用錯腳位去推反而黑屏，見 SOURCE.md）。
// 所以這裡全部是 no-op：保留介面是為了以後換板子版本時有地方改，不要在別處散落 GPIO 號碼。
namespace board {

inline bool backlight_init() { return true; }
inline void backlight_on() {}
inline void backlight_off() {}

}  // namespace board
