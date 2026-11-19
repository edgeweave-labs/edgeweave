#pragma once
// I2C，兩條獨立的匯流排（V2 官方 ESP-IDF/11_FactoryProgram：i2c_bsp.c 的 i2c_master_Init）：
//   系統匯流排 I2C_NUM_0，SDA=GPIO47、SCL=GPIO48：TCA9554（0x20）、RTC、IMU、音訊 codec。這裡的 i2c_init() 建它，開機一次、不釋放。
//   觸控匯流排 I2C_NUM_1，SDA=GPIO17、SCL=GPIO18、位址 0x3B：board_touch.cpp 自己建。
// 兩條都是內部上拉＋glitch_ignore_cnt 7，和官方一樣。數值對應 boards/waveshare-esp32-s3-touch-lcd-3.49.toml 的
// [pins.i2c_shared]／[pins.touch]（tests 會核對）。
// 這裡另外放開機診斷：掃描與階段探測。診斷只讀，不寫任何裝置。
#include <cstdint>

#include "driver/i2c_master.h"

namespace board {

inline constexpr int kSysSda = 47;
inline constexpr int kSysScl = 48;

inline constexpr int kTouchSda = 17;
inline constexpr int kTouchScl = 18;
inline constexpr uint8_t kTouchAddr = 0x3B;

struct I2cPair {
  const char *name;
  int sda;
  int scl;
};

// 建系統匯流排（I2C_NUM_0）。只做一次；失敗回 false（擴充器、背光、面板重置都會跟著用不了）。
bool i2c_init();
i2c_master_bus_handle_t system_bus();

// 掃系統匯流排 0x08–0x77，印一行 `i2c scan sda=47 scl=48: 0x18 0x20 0x40 0x51 0x6b`（用現成的匯流排，不另開、不釋放，
// 不然會把 TCA9554 的 SDA/SCL 路由搶走）。
void i2c_scan_system();

// 開機診斷（INFO log）：對清單裡的每一組 SDA/SCL 掃 0x08–0x77，一行一組，例如
//   i2c scan sda=17 scl=18: (none)
// 清單只放觸控匯流排的兩個方向（系統匯流排的 47/48 已被 i2c_init 的常駐匯流排佔用，由 i2c_scan_system 掃）。
// 每組先印一行閒置電位（內部上拉關掉時量到的高低；0＝沒有外部上拉或線被拉低）。掃完釋放匯流排。
// 掃到 TCA9554（0x20）時只讀它的四個暫存器（輸入／輸出／極性／方向）並印出，不寫。幾十毫秒內完成。
void i2c_scan(const I2cPair *pairs, int count);

// 診斷：在開機的某個階段探測觸控位址一次（只在觸控匯流排上；display_init 的 boot 與 after-panel-init 兩個階段用）（或最多等 wait_ms，每 20 ms 一次直到 ACK），印一行
//   i2c probe stage=<stage> sda=17 scl=18 0x3b: ack (after 0 ms) | nack (waited 400 ms) | timeout
// 用來看觸控是哪個階段消失／出現（面板重置之後觸控韌體要重載，AXS15231B 資料手冊 §4.1.2：重置後至少 200 ms 才開始回應）。
void i2c_probe_touch(const char *stage, uint32_t wait_ms);

}  // namespace board
