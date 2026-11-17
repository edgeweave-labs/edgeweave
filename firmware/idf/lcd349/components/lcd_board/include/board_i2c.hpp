#pragma once
// I2C 共用匯流排（觸控用：SDA=GPIO17、SCL=GPIO18）。RTC／IMU 現在用不到，不裝。
namespace board {

bool i2c_init();

}  // namespace board
