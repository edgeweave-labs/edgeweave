// 電子紙：framebuffer（palette 索引，每像素 1 byte）→ 面板。名字→面板色索引的對照在 e1002_logic，驅動在 ed2208。
#pragma once

#include <cstdint>

namespace board {

// 這一次怎麼刷：整頁，或只驅動 (x, y, w, h) 這個視窗（節點核心 node_present 的內容；沒對齊，板子自己依面板的限制放大）。
struct Present {
  bool partial = false;
  int x = 0, y = 0, w = 0, h = 0;
  unsigned partial_n = 0;  // 這一次之後的連續局部次數（整頁＝0），只給 log 看
};

// 把 fb 交給面板並阻塞到刷新完成（約 15–20 秒；局部刷新也一樣久：Spectra 6 沒有快速波形）。palette 是這塊板子 display.scene 的色名清單（索引＝fb 的值）。
// info 為 nullptr＝整頁。局部時 fb 仍是完整的新畫面，只有視窗內的像素會送給面板。
// 0 成功、-1 失敗（尺寸不對、palette 有面板沒有的顏色、視窗在面板外、SPI 失敗）。每次都印
// "epd refresh mode=full|partial rect=x,y,w,h n=<連續局部次數> busy_ms=… drf_ms=…"。
int display_present(const uint8_t *fb, int width, int height, const char *const *palette, unsigned palette_count, const Present *info = nullptr);

// 六條純色直條（黑、白、黃、紅、藍、綠，由左到右），給人眼一眼判斷面板有沒有動、顏色對不對。走和正式畫面同一條路（色名→面板索引→送出）。
int display_testcard();

// 這次開機已經刷新過幾次（深睡醒來不歸零，斷電歸零）。
uint32_t display_refresh_count();

}  // namespace board
