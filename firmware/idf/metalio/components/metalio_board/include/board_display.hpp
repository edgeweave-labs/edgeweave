// 墨水屏：SSD1677（GDEM0397T81，面板橫向 800×480，單色）。場景與觸控是直向 480×800，旋轉在這一層（metalio_logic.c 的 ml_idx_to_panel）。
#pragma once

#include <cstdint>

namespace board {

struct Present {
  bool partial = false;   // node_core 的決策：局部（false＝整頁）
  // 局部時：改變的外框（直向場景座標；沒對齊）。板子把它換成面板上的 RAM 視窗（x 對齊 8 個像素，SOURCE.md 偏差 34），只轉換與送出那一塊。
  // 全 0（或和場景一樣大）＝整面板。整頁時只用來記 log。
  int x = 0, y = 0, w = 0, h = 0;
  unsigned ghost = 0;  // 決策當下全螢幕最大的格子殘影債（log 用）
  // 整頁的種類（partial＝false 時才看）：fast＝快速整頁（核心清殘影用，原廠 FULL_FAST）；standby＝待機頁／關機畫面（原廠 STANDBY，和一般整頁同一個命令）。
  // 面板內容不可信（第一次、重新初始化之後、上一次失敗）時一律當一般整頁，不用快速。
  bool fast = false;
  bool standby = false;
  // 局部時，rect 是「這一張和上一次同一個 owner 送來的那一張」的差異外框。板子只在「上一次成功的 present 也是同一個 owner（而且 owner != 0）」時才相信 rect、只送視窗；
  // 否則（owner＝0、換了 owner、第一次、失敗之後）rect 不可信，局部就整面板寫入（影子才是面板上畫面的真相，整面板寫入會把所有不一樣的像素都修正）。
  // 節點核心的 present 是 kOwnerNode（它拿存檔的舊畫面比）；直接畫面的呼叫端（測試圖、救援畫面、關機畫面）不填，永遠是 0。
  int owner = 0;
};
constexpr int kOwnerNode = 1;
constexpr int kOwnerBench = 2;

// 最近一次 display_present 的分項時間（毫秒）：旋轉（含打包）、送出（SPI、載 LUT、命令；不含最後等 BUSY）、等 BUSY（面板真正在刷新）。M0 排版試驗用。
struct PresentStats {
  uint32_t rotate_ms = 0, send_ms = 0, busy_ms = 0;
  uint32_t prep_ms = 0;   // 上一次局部刷新留下的 RAM 收尾（frame_begin），不含在 send_ms 裡
  bool partial = false;
  int mode = 0;           // ML_RM_*：這一次真正用的刷新模式
  int rect_w = 0, rect_h = 0;   // 局部時實際送出的面板視窗（像素）；整面板＝800×480
};
const PresentStats &display_last_stats();

// 建 SPI、配 DMA 緩衝、重置並初始化面板（原廠 metalio_epd.cc 的順序）。失敗回 false（記 log）；之後 display_present 會再嘗試重新初始化，不會當機。
bool display_init();
bool display_present_ready();   // 目前面板是不是可用（初始化成功過且最近一次刷新沒失敗）

// 面板的互斥鎖（遞迴）：display_present 自己會拿；系統要在 light sleep 前確定沒有刷新進行中、或要畫關機畫面時，用 display_acquire 拿住整段（等最多 timeout_ms）。
// 拿到才回 true，之後一定要 display_release。
bool display_acquire(uint32_t timeout_ms);
void display_release();
// Allow (on) or forbid the CPU to sleep through the wait that ends a refresh (SOURCE.md 53: light sleep with the BUSY line as a wake source). The power loop allows it for the minute tick, where the radio is off,
// and forbids it before the radio comes up: a light sleep with Wi-Fi running is not allowed. The flag is set with the panel lock held, so it never changes in the middle of a refresh; it waits for one that is running.
// Returns false when the panel lock could not be taken (the flag is unchanged).
bool display_busy_sleep(bool on);
// 關機畫面刷完之後呼叫：之後所有 display_present 一律回 -1、不碰面板（原廠 ShowPoweredOffScreen 的 freeze_updates，免得 Hub 推的新畫面蓋掉關機畫面）。不可逆（要重開機）。
void display_freeze();

// 優化檔（0xC4／0xCC，原廠 SSD1677_EPD_OPT_PATH＝1）開關；預設關（原廠預設）。優化檔刷完類比電路還開著，板子層會在閒置約 2 秒後把它關掉
// （display_freeze 時也關）。這個函式只給試驗（EW_EPD_BENCH）與 Kconfig METALIO_EPD_OPT_PATH 用，節點程式不要碰。
bool display_set_opt_path(bool opt);

// 4 灰（原廠 GrayOverlayAfterBwBase）：面板上要先有黑白底（剛 display_present 過）；lsb、msb 各 48,000 bytes、面板版面（800×480，每列 100 bytes，1＝亮）。
// (lsb,msb)＝(0,1) 淺灰、(1,1) 深灰、(0,0) 不動。會阻塞到做完。回 0 成功、-1 失敗（下一次 display_present 從硬體重置重來、整頁）。系統目前沒有任何地方用它，試驗（EW_EPD_BENCH）用。
int display_present_gray(const uint8_t *lsb, const uint8_t *msb);

// framebuffer（每像素 1 byte＝palette 索引，直向 480×800）→ 面板。會阻塞到刷新完成（整頁約 2 秒、局部約 0.5 秒，真機待量）。
// palette 是節點宣告的色名（只認 white／black，不認得的色名拒絕，不默默顯示成黑）。回 0 成功、-1 失敗（面板沒回應、BUSY 逾時…；下一次一定整頁並重新初始化）。
int display_present(const uint8_t *fb, int w, int h, const char *const *palette, unsigned palette_count, const Present *p);

}  // namespace board
