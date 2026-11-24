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

// 目前有沒有外部供電輸入：REG 0x1E bits[2:0]（VBUS_STAT）原值寫進 *stat（0＝無輸入；原廠 cx25601n_get_vbus_stat）。讀不到（沒掛上、逾時）回 false，*stat 不動。
bool charger_vbus_stat(uint8_t *stat);

// 充電狀態：REG 0x1E bits[4:3]（CHG_STAT）原值（0＝沒在充或已終止、1＝涓流／預充／恆流、2＝恆壓、3＝補電；原廠 cx25601n_get_chrg_stat）。讀不到回 false，*stat 不動。
bool charger_chg_stat(uint8_t *stat);
// REG 0x1E 整個位元組（只給記錄用：看 VBUS_STAT 之外還有沒有可靠的輸入位元；偏差 51）。讀不到回 false。
bool charger_status_raw(uint8_t *raw);

// light sleep 前後（原廠 cx25601n_vreg_suspend_for_sleep／resume_after_sleep）：維護任務暫停，不在睡眠前後做 I2C 與再充判斷；醒來後下一輪照常。
void charger_suspend_for_sleep();
void charger_resume_after_sleep();

}  // namespace board
