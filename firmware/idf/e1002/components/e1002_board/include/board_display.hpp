// 電子紙：framebuffer（palette 索引，每像素 1 byte）→ 面板。名字→面板色索引的對照在 e1002_logic，驅動在 ed2208。
#pragma once

#include <cstdint>

namespace board {

// 把 fb 交給面板並阻塞到刷新完成（約 15–20 秒）。palette 是這塊板子 display.scene 的色名清單（索引＝fb 的值）。
// 0 成功、-1 失敗（尺寸不對、palette 有面板沒有的顏色、SPI 失敗）。每次都印 "epd refresh n=… busy_ms=…"。
int display_present(const uint8_t *fb, int width, int height, const char *const *palette, unsigned palette_count);

// 六條純色直條（黑、白、黃、紅、藍、綠，由左到右），給人眼一眼判斷面板有沒有動、顏色對不對。走和正式畫面同一條路（色名→面板索引→送出）。
int display_testcard();

// 這次開機已經刷新過幾次（深睡醒來不歸零，斷電歸零）。
uint32_t display_refresh_count();

}  // namespace board
