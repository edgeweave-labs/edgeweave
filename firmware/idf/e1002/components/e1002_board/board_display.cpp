#include "board_display.hpp"

#include <cstring>

#include "board_keys.hpp"
#include "e1002_logic.h"
#include "ed2208.h"
#include "esp_attr.h"
#include "esp_log.h"

namespace board {
namespace {

const char *kTag = "e1002";

// 深睡醒來不清、斷電才歸零（RTC 慢速記憶體）。只是證據用的計數，不影響行為。
RTC_DATA_ATTR uint32_t g_refresh_n = 0;

struct FbSource {
  const uint8_t *fb;
  uint8_t map[16];
  e1002_rect win;  // 局部刷新時的視窗（已對齊）
};

size_t fill_from_fb(void *ctx, size_t offset, uint8_t *dst, size_t max) {
  auto *s = static_cast<FbSource *>(ctx);
  const size_t total = ED2208_PACKED_BYTES;
  size_t n = max < total - offset ? max : total - offset;
  return e1002_pack_pixels(s->fb + 2 * offset, 2 * n, s->map, dst);
}

size_t fill_window(void *ctx, size_t offset, uint8_t *dst, size_t max) {
  auto *s = static_cast<FbSource *>(ctx);
  return e1002_pack_window(s->fb, ED2208_WIDTH, &s->win, s->map, offset, dst, max);
}

// win 為 nullptr＝整頁。
int refresh(ed2208_fill_fn fill, void *ctx, const char *what, const e1002_rect *win, unsigned partial_n) {
  ed2208_stats st;
  // 刷新要 15–20 秒、核心被阻塞在這裡：等面板的時候由板子層繼續取樣按鍵，按下去的事件排隊，刷新完核心再照順序補送（不然這段時間的按鍵就丟了）。
  ed2208_set_idle_hook(keys_sample);
  const int rc = win == nullptr ? ed2208_refresh(fill, ctx, &st) : ed2208_refresh_window(fill, ctx, win, &st);
  ed2208_set_idle_hook(nullptr);
  ++g_refresh_n;
  const e1002_rect all = {0, 0, ED2208_WIDTH, ED2208_HEIGHT};
  const e1002_rect &r = win == nullptr ? all : *win;
  // 驅動回報成功不算證據：BUSY 實際等了多久才是。正常 drf_ms 約 15000–20000（局部刷新也一樣久）；幾十毫秒就返回代表 BUSY 極性不對或面板沒在刷新。
  ESP_LOGI(kTag, "epd refresh mode=%s rect=%d,%d,%d,%d n=%u busy_ms=%u pon_ms=%u drf_ms=%u pof_ms=%u timeout=%d rc=%d what=%s total=%u",
           win == nullptr ? "full" : "partial", r.x, r.y, r.w, r.h, partial_n, static_cast<unsigned>(st.busy_ms), static_cast<unsigned>(st.pon_ms),
           static_cast<unsigned>(st.drf_ms), static_cast<unsigned>(st.pof_ms), st.timed_out, rc, what, static_cast<unsigned>(g_refresh_n));
  if (rc == 0 && st.drf_ms < 1000) {
    ESP_LOGW(kTag, "epd refresh: BUSY returned after only %u ms; check the BUSY polarity or whether the panel is really refreshing",
             static_cast<unsigned>(st.drf_ms));
  }
  return rc == 0 ? 0 : -1;
}

}  // namespace

int display_present(const uint8_t *fb, int width, int height, const char *const *palette, unsigned palette_count, const Present *info) {
  if (width != ED2208_WIDTH || height != ED2208_HEIGHT) {
    ESP_LOGE(kTag, "epd refresh: scene is %dx%d, the panel is %dx%d", width, height, ED2208_WIDTH, ED2208_HEIGHT);
    return -1;
  }
  FbSource src;
  src.fb = fb;
  const unsigned bad = e1002_build_map(palette, palette_count, src.map);
  if (bad != 0) {
    ESP_LOGE(kTag, "epd refresh: %u palette colors have no panel index; refusing to show them as white", bad);
    return -1;
  }
  if (info != nullptr && info->partial) {
    if (e1002_align_window(info->x, info->y, info->w, info->h, &src.win) != 0) {
      ESP_LOGE(kTag, "epd refresh: partial window %d,%d,%d,%d is outside the panel", info->x, info->y, info->w, info->h);
      return -1;
    }
    return refresh(fill_window, &src, "scene", &src.win, info->partial_n);
  }
  return refresh(fill_from_fb, &src, "scene", nullptr, 0);
}

namespace {

// 測試圖：stripe 0..5 的色名，由左到右。
const char *const kStripes[6] = {"black", "white", "yellow", "red", "blue", "green"};

struct CardSource {
  uint8_t map[16];
};

size_t fill_card(void *ctx, size_t offset, uint8_t *dst, size_t max) {
  auto *s = static_cast<CardSource *>(ctx);
  const size_t total = ED2208_PACKED_BYTES;
  const size_t n = max < total - offset ? max : total - offset;
  uint8_t row[ED2208_WIDTH];
  // 一次一列像素（列內每個 byte 兩個像素），列起點對齊 ED2208_WIDTH/2 bytes。
  size_t done = 0;
  while (done < n) {
    const size_t pos = offset + done;                  // packed byte 位置
    const size_t y_off = pos % (ED2208_WIDTH / 2);     // 這一列已經過了幾個 byte
    const size_t take = (ED2208_WIDTH / 2 - y_off) < (n - done) ? (ED2208_WIDTH / 2 - y_off) : (n - done);
    for (size_t k = 0; k < 2 * take; ++k) {
      const size_t x = 2 * y_off + k;
      row[k] = static_cast<uint8_t>(x * 6 / ED2208_WIDTH);  // 0..5：直條編號，同時是 map 的索引
    }
    e1002_pack_pixels(row, 2 * take, s->map, dst + done);
    done += take;
  }
  return n;
}

}  // namespace

int display_testcard() {
  CardSource c;
  std::memset(c.map, 0, sizeof(c.map));
  for (unsigned i = 0; i < 6; ++i) {
    const uint8_t px = e1002_panel_index(kStripes[i]);
    if (px == E1002_PX_INVALID) {
      return -1;
    }
    c.map[i] = px;
  }
  return refresh(fill_card, &c, "testcard", nullptr, 0);
}

uint32_t display_refresh_count() { return g_refresh_n; }

}  // namespace board
