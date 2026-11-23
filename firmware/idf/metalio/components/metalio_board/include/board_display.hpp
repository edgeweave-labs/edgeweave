// 墨水屏：SSD1677（GDEM0397T81，面板橫向 800×480，單色）。場景與觸控是直向 480×800，旋轉在這一層（metalio_logic.c 的 ml_idx_to_panel）。
#pragma once

#include <cstdint>

namespace board {

struct Present {
  bool partial = false;   // node_core 的決策：局部（false＝整頁）
  int x = 0, y = 0, w = 0, h = 0;  // 改變的外框（直向場景座標；只用來記 log：原廠局刷每次都整幀寫入，見 SOURCE.md）
  unsigned partial_n = 0;  // 這次之後的連續局部次數
};

// 最近一次 display_present 的分項時間（毫秒）：旋轉（含打包）、送出（SPI、載 LUT、命令；不含最後等 BUSY）、等 BUSY（面板真正在刷新）。M0 排版試驗用。
struct PresentStats {
  uint32_t rotate_ms = 0, send_ms = 0, busy_ms = 0;
  bool partial = false;
};
const PresentStats &display_last_stats();

// 建 SPI、配 DMA 緩衝、重置並初始化面板（原廠 metalio_epd.cc 的順序）。失敗回 false（記 log）；之後 display_present 會再嘗試重新初始化，不會當機。
bool display_init();
bool display_present_ready();   // 目前面板是不是可用（初始化成功過且最近一次刷新沒失敗）

// 面板的互斥鎖（遞迴）：display_present 自己會拿；系統要在 light sleep 前確定沒有刷新進行中、或要畫關機畫面時，用 display_acquire 拿住整段（等最多 timeout_ms）。
// 拿到才回 true，之後一定要 display_release。
bool display_acquire(uint32_t timeout_ms);
void display_release();
// 關機畫面刷完之後呼叫：之後所有 display_present 一律回 -1、不碰面板（原廠 ShowPoweredOffScreen 的 freeze_updates，免得 Hub 推的新畫面蓋掉關機畫面）。不可逆（要重開機）。
void display_freeze();

// framebuffer（每像素 1 byte＝palette 索引，直向 480×800）→ 面板。會阻塞到刷新完成（整頁約 2 秒、局部約 0.5 秒，真機待量）。
// palette 是節點宣告的色名（只認 white／black，不認得的色名拒絕，不默默顯示成黑）。回 0 成功、-1 失敗（面板沒回應、BUSY 逾時…；下一次一定整頁並重新初始化）。
int display_present(const uint8_t *fb, int w, int h, const char *const *palette, unsigned palette_count, const Present *p);

}  // namespace board
