#pragma once
// I2C：觸控自己建匯流排（board_touch.cpp，SDA=GPIO17、SCL=GPIO18、位址 0x3B）。RTC／IMU 現在用不到，不裝。
// 這裡只放（1）觸控匯流排的腳位與位址（board_touch／診斷共用，數值對應 boards/waveshare-esp32-s3-touch-lcd-3.49.toml
// 的 [pins.touch]，tests/test_touch_diag.py 會核對）和（2）開機診斷：掃描與逐階段探測。診斷只讀，不寫任何裝置。
#include <cstdint>

namespace board {

inline constexpr int kTouchSda = 17;
inline constexpr int kTouchScl = 18;
inline constexpr uint8_t kTouchAddr = 0x3B;

struct I2cPair {
  const char *name;
  int sda;
  int scl;
};

bool i2c_init();

// 開機診斷（INFO log）：對清單裡的每一組 SDA/SCL 掃 0x08–0x77，一行一組，例如
//   i2c scan sda=17 scl=18: 0x20 0x3b
// 每組先印一行閒置電位（內部上拉關掉時量到的高低；0＝沒有外部上拉或線被拉低）。掃完釋放匯流排。
// 掃到 TCA9554（0x20）時只讀它的四個暫存器（輸入／輸出／極性／方向）並印出，不寫。幾十毫秒內完成。
void i2c_scan(const I2cPair *pairs, int count);

// 診斷：在開機的某個階段探測觸控位址一次（或最多等 wait_ms，每 20 ms 一次直到 ACK），印一行
//   i2c probe stage=<stage> sda=17 scl=18 0x3b: ack (after 0 ms) | nack (waited 400 ms) | timeout
// 用來看觸控是哪個階段消失／出現（面板重置之後觸控韌體要重載，AXS15231B 資料手冊 §4.1.2：重置後至少 200 ms 才開始回應）。
void i2c_probe_touch(const char *stage, uint32_t wait_ms);

}  // namespace board
