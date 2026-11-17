// I2C 匯流排由觸控的驅動自己建（board_touch.cpp），這裡只留介面佔位：
// 以後 RTC／IMU 要用時再把共用匯流排搬過來，現在不建第二條。
#include "board_i2c.hpp"

namespace board {

bool i2c_init() { return true; }

}  // namespace board
