// 電子紙刷新量測：每一項各做 kRuns 次，一次一行 log（tag epd_bench）：
//   item=<名稱> run=<第幾次> mode=<實際用的刷新模式> win=<實際送出的視窗，面板像素> send_ms busy_ms prep_ms rotate_ms total_ms rc
// send_ms＝送資料與命令（不含最後等 BUSY）、busy_ms＝面板真正在刷新、prep_ms＝上一次局部刷新留下的 RAM 收尾（frame_begin）、rotate_ms＝轉換、total_ms＝整個 display_present。
// 全部直接走板子層的 display_present（和節點同一條路），只是 owner 是 kOwnerBench，外框由這裡保證涵蓋改變的範圍。
#include "epd_bench.h"

#include <cstdio>
#include <cstring>

#include "board_display.hpp"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "fbstore.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "metalio_logic.h"

namespace {

constexpr const char *kTag = "epd_bench";
constexpr int kRuns = 3;
constexpr int kW = ML_LOGIC_W, kH = ML_LOGIC_H;
constexpr uint32_t kPhotoWaitMs = 30000;   // 拍照的等待：每個鬼影階段之後停這麼久，讓人拍

const epd_bench_env *g_env = nullptr;

void fill(int x, int y, int w, int h, uint8_t v) {
  for (int yy = y; yy < y + h && yy < kH; yy++) {
    memset(g_env->fb + static_cast<size_t>(yy) * kW + x, v, static_cast<size_t>(w));
  }
}

void invert(int x, int y, int w, int h) {
  for (int yy = y; yy < y + h; yy++) {
    uint8_t *row = g_env->fb + static_cast<size_t>(yy) * kW + x;
    for (int xx = 0; xx < w; xx++) {
      row[xx] ^= 1;
    }
  }
}

// 棋盤：block 像素一格，黑白交錯（0＝白、1＝黑）
void checker(int block) {
  for (int y = 0; y < kH; y++) {
    for (int x = 0; x < kW; x++) {
      g_env->fb[static_cast<size_t>(y) * kW + x] = static_cast<uint8_t>(((x / block) + (y / block)) & 1);
    }
  }
}

const char *mode_name(int m) {
  static const char *const kName[] = {"full", "fast", "partial", "standby", "gray"};
  return m >= 0 && m < 5 ? kName[m] : "?";
}

// 送一張畫面並記一行。回傳 display_present 的結果。
int present(const char *item, int run, board::Present p) {
  p.owner = board::kOwnerBench;
  const int64_t t0 = esp_timer_get_time();
  const int rc = board::display_present(g_env->fb, kW, kH, g_env->palette, g_env->palette_count, &p);
  const uint32_t total = static_cast<uint32_t>((esp_timer_get_time() - t0) / 1000);
  const board::PresentStats &s = board::display_last_stats();
  ESP_LOGI(kTag, "item=%s run=%d mode=%s win=%dx%d send_ms=%u busy_ms=%u prep_ms=%u rotate_ms=%u total_ms=%u rc=%d", item, run, mode_name(s.mode), s.rect_w, s.rect_h,
           static_cast<unsigned>(s.send_ms), static_cast<unsigned>(s.busy_ms), static_cast<unsigned>(s.prep_ms), static_cast<unsigned>(s.rotate_ms),
           static_cast<unsigned>(total), rc);
  return rc;
}

board::Present full_of(bool fast, bool standby) {
  board::Present p;
  p.w = kW;
  p.h = kH;
  p.fast = fast;
  p.standby = standby;
  return p;
}

board::Present partial_of(int x, int y, int w, int h) {
  board::Present p;
  p.partial = true;
  p.x = x;
  p.y = y;
  p.w = w;
  p.h = h;
  return p;
}

// 局部項目：先整頁畫底（不計），再把 (x,y,w,h) 這塊翻轉 kRuns 次、每次局部刷新那一塊
void region_item(const char *item, int x, int y, int w, int h) {
  checker(80);
  present("setup", 0, full_of(false, false));
  for (int r = 1; r <= kRuns; r++) {
    invert(x, y, w, h);
    present(item, r, partial_of(x, y, w, h));
  }
}

void photo_wait(const char *what) {
  ESP_LOGI(kTag, "PHOTO %s: photograph the panel now (waiting %u s)", what, static_cast<unsigned>(kPhotoWaitMs / 1000));
  vTaskDelay(pdMS_TO_TICKS(kPhotoWaitMs));
}

// 鬼影圖：上方 0..119 是從不動的參考帶（左半黑、右半白）；下方 160..799 是 40 像素的棋盤，每次局部都整塊反相（最容易累積殘影）
void ghost_test() {
  constexpr int kTop = 160;
  checker(40);
  fill(0, 0, kW, 120, 0);
  fill(0, 0, kW / 2, 120, 1);
  fill(0, 120, kW, kTop - 120, 0);
  present("ghost_setup", 0, full_of(false, false));
  for (int i = 1; i <= 10; i++) {
    invert(0, kTop, kW, kH - kTop);
    present("ghost_partial", i, partial_of(0, kTop, kW, kH - kTop));
  }
  photo_wait("A after 10 partial refreshes (the picture is the setup picture again; look for leftovers of the inverted blocks)");
  invert(0, kTop, kW, kH - kTop);
  present("ghost_partial", 11, partial_of(0, kTop, kW, kH - kTop));
  present("ghost_fast_full", 1, full_of(true, false));
  photo_wait("B after one more partial + one fast full of the same picture");
  present("ghost_normal_full", 1, full_of(false, false));
  photo_wait("C after a normal full refresh of the same picture (the reference: no leftovers expected)");
}

// 4 灰：白、淺灰、深灰、黑四條（沿面板 x 方向各 200 像素）
void gray_test() {
  fill(0, 0, kW, kH, 0);
  fill(0, 600, kW, kH - 600, 1);   // 場景 y 600..799＝面板 x 600..799：黑底
  present("gray_base", 0, full_of(false, false));
  uint8_t *lsb = static_cast<uint8_t *>(heap_caps_calloc(1, ML_PANEL_BYTES, MALLOC_CAP_SPIRAM));
  uint8_t *msb = static_cast<uint8_t *>(heap_caps_calloc(1, ML_PANEL_BYTES, MALLOC_CAP_SPIRAM));
  if (lsb == nullptr || msb == nullptr) {
    ESP_LOGE(kTag, "item=gray no PSRAM for the two planes");
  } else {
    for (int py = 0; py < ML_PANEL_H; py++) {
      for (int px = 200; px < 600; px++) {
        const bool dark = px >= 400;       // 200..399 淺灰（只有 MSB）、400..599 深灰（LSB＋MSB）
        const int i = py * (ML_PANEL_W / 8) + (px >> 3);
        const uint8_t bit = static_cast<uint8_t>(0x80u >> (px & 7));
        msb[i] |= bit;
        if (dark) {
          lsb[i] |= bit;
        }
      }
    }
    for (int r = 1; r <= kRuns; r++) {
      const int64_t t0 = esp_timer_get_time();
      const int rc = board::display_present_gray(lsb, msb);
      const board::PresentStats &s = board::display_last_stats();
      ESP_LOGI(kTag, "item=gray run=%d mode=%s win=%dx%d send_ms=%u busy_ms=%u prep_ms=%u rotate_ms=%u total_ms=%u rc=%d", r, mode_name(s.mode), s.rect_w, s.rect_h,
               static_cast<unsigned>(s.send_ms), static_cast<unsigned>(s.busy_ms), static_cast<unsigned>(s.prep_ms), static_cast<unsigned>(s.rotate_ms),
               static_cast<unsigned>((esp_timer_get_time() - t0) / 1000), rc);
      if (rc != 0) {
        break;
      }
    }
    photo_wait("D four gray steps: white | light gray | dark gray | black (bands along the long edge)");
  }
  heap_caps_free(lsb);
  heap_caps_free(msb);
}

void run_modes(const char *suffix) {
  char name[40];
  checker(80);
  for (int r = 1; r <= kRuns; r++) {   // 整頁三種：每次畫面都不一樣（反相）才是真的整頁刷新
    invert(0, 0, kW, kH);
    snprintf(name, sizeof(name), "full%s", suffix);
    present(name, r, full_of(false, false));
  }
  for (int r = 1; r <= kRuns; r++) {
    invert(0, 0, kW, kH);
    present("fast_full", r, full_of(true, false));   // 快速整頁沒有優化檔之分（0xD7 兩邊相同）
    if (suffix[0] != '\0') {
      break;                                          // 優化檔那一輪只量一次當對照
    }
  }
  if (suffix[0] == '\0') {
    for (int r = 1; r <= kRuns; r++) {
      invert(0, 0, kW, kH);
      present("standby_full", r, full_of(false, true));
    }
  }
  snprintf(name, sizeof(name), "partial_whole%s", suffix);
  region_item(name, 0, 0, kW, kH);
  snprintf(name, sizeof(name), "partial_line%s", suffix);
  region_item(name, 0, 380, kW, 40);        // 一行字（40 像素高、整個寬）
  snprintf(name, sizeof(name), "partial_quarter%s", suffix);
  region_item(name, 120, 200, 240, 400);    // 四分之一螢幕
  snprintf(name, sizeof(name), "partial_half%s", suffix);
  region_item(name, 0, 400, kW, 400);       // 半個螢幕
}

}  // namespace

extern "C" void epd_bench_run(const epd_bench_env *env) {
  g_env = env;
  if (!board::display_present_ready()) {
    ESP_LOGE(kTag, "the panel is not ready; no benchmark");
    return;
  }
  ESP_LOGI(kTag, "begin: item run mode win send_ms busy_ms prep_ms rotate_ms total_ms; times are milliseconds");
  run_modes("");
  ESP_LOGI(kTag, "optimised waveform path (0xC4/0xCC) from here");
  if (board::display_set_opt_path(true)) {
    run_modes("_opt");
    board::display_set_opt_path(false);
  } else {
    ESP_LOGE(kTag, "could not switch to the optimised path");
  }
  gray_test();
  ghost_test();
  // 收尾：面板上留著鬼影圖，而節點存檔裡是別的畫面，節點開機後「沒變就不刷新」會把測試圖留在螢幕上。
  // 把存檔寫成一張不可能是真場景的棋盤（0x55），節點的第一次刷新一定看到差異、畫出自己的畫面。
  static uint8_t junk[ML_LOGIC_W * ML_LOGIC_H / 8];
  memset(junk, 0x55, sizeof(junk));
  (void)fbstore_put(junk, sizeof(junk));
  ESP_LOGI(kTag, "done");
}
