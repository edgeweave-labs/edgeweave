// CX25601N 充電 IC：初始化序列與背景維護任務，從原廠 main/boards/common/power/cx25601n.cc 逐項照抄（暫存器位址、位元、私有解鎖序列、
// 預設 VREG 4400 mV／ITERM 60 mA／IPRECHG 240 mA、關 DPDM 與看門狗、EN_TERM 與再充 kick、欠壓 BATFET shutdown），
// 去掉 PowerPolicy 的除錯探針與 OTG；加上 I2C 逾時與失敗計數。
#pragma once

#include <cstdint>

#include "driver/i2c_master.h"

namespace board {

// 掛上並照原廠初始化，之後開一個維護任務。晶片讀不到回 false（不當機）。ichg_ma＝充電電流（原廠預設 1000）。
bool charger_init(i2c_master_bus_handle_t bus, uint32_t ichg_ma);
bool charger_ready();

}  // namespace board
