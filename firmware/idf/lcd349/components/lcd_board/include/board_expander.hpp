#pragma once
// TCA9554 I/O 擴充（系統 I2C，位址 0x20）。腳位以 owner 的 repo 為準（見 SOURCE.md）：
//   edgeweave-labs/esp32-s3-touch-lcd-3.49 的 board_pins.h／expander.c
// 數值對應 boards/waveshare-esp32-s3-touch-lcd-3.49.toml 的 [pins.expander]（tests/test_v2_bringup.py 會核對）。
//
// 開機只驅動兩條線：BL_EN（背光電源，on/off）和 LCD_RST（面板重置）；TOUCH_INT 設成輸入。
// 不驅動 NS_MODE（EXIO7，喇叭功放）。SYS_EN（EXIO6，電池鎖存）由 app_main 在擴充器就緒後立刻拉高，理由見那裡的註解。
// 擴充器自己的中斷腳 GPIO8（V2：GPIO8 是 EXIO_INT，不是背光；GPIO21 是 LCD_TE，不是重置）只在一件事上用：深睡的觸控喚醒源
// （觸控 INT → EXIO0 → TCA9554 的 INT 輸出 → GPIO8，低電位有效，開汲極）。睡前由 exio_int_clear 讀輸入暫存器把它放開並確認回高，
// app_main 才把它加進 ext1 喚醒；其餘時間不碰（不當背光、不當重置、不用中斷）。
#include <cstdint>

namespace board {

inline constexpr int kExioTouchInt = 0;  // toml: pins.expander.touch_int
inline constexpr int kExioBlEn = 1;      // toml: pins.expander.bl_en     背光電源
inline constexpr int kExioLcdRst = 5;    // toml: pins.expander.lcd_rst   面板重置
inline constexpr int kExioSysEn = 6;     // toml: pins.expander.sys_en    電池鎖存
inline constexpr int kExioIntGpio = 8;   // toml: pins.expander.int_gpio  TCA9554 的 INT 輸出接到 ESP 的哪一腳（深睡觸控喚醒源）

// 需要 i2c_init() 已成功。失敗（擴充器沒回應）回 false，面板就沒辦法重置也沒有背光。
bool expander_init();
bool expander_ready();
// bit 是上面的 kExio*。擴充器沒起來或 I2C 失敗回 false。
bool expander_set(int bit, bool level);
// 讀一次輸入暫存器（TCA9554 的 INT 要這樣讀過才放開）；bits 可為 nullptr。擴充器沒起來或 I2C 失敗回 false。
bool expander_read_inputs(uint32_t *bits);
// 睡前把 TCA9554 的 INT 放開：最多讀 tries 次輸入暫存器（每次之後等 2 ms），GPIO8 回高就回 true；
// 放不開（INT 一直被拉低）或擴充器不可用回 false，呼叫端就不要把它設成喚醒源（否則一睡下去就被叫醒）。
// bits（可為 nullptr）：最後一次讀到的輸入暫存器；睡前的值就是下一次醒來判斷「是哪一腳動了」的基準。
bool exio_int_clear(int tries, uint32_t *bits = nullptr);
// 把一條線加進輸出（只給 SYS_EN 用；開機的輸出遮罩只有 BL_EN 和 LCD_RST）。
bool expander_set_output(int bit);

}  // namespace board
