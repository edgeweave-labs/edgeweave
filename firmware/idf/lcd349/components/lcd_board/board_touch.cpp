// 觸控：AXS15231B 內建觸控走 I2C（位址 0x3B），用官方 esp_lcd_touch 的 axs15231b 驅動輪詢。
// INT 腳經過 TCA9554（EXIO0）且官方範例也不用，這裡不接中斷：每次 poll 讀一次。
// 觸控座標是面板原生座標（172×640），這裡對回場景座標（640×172，和 display 的旋轉一致，B 段點了驗）。
#include "board_touch.hpp"

#include "board_display.hpp"
#include "board_i2c.hpp"
#include "board_rotate.hpp"
#include "driver/i2c_master.h"
#include "esp_lcd_axs15231b.h"
#include "esp_lcd_panel_io.h"
#include "esp_lcd_touch.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "touch_backoff.h"
#include "touch_stream.h"

namespace board {
namespace {

constexpr const char *kTag = "touch";
constexpr gpio_num_t kSda = static_cast<gpio_num_t>(kTouchSda);  // 腳位與位址的定義在 board_i2c.hpp（診斷共用）
constexpr gpio_num_t kScl = static_cast<gpio_num_t>(kTouchScl);
constexpr uint8_t kAddr = kTouchAddr;
constexpr uint32_t kI2cHz = 300 * 1000;

esp_lcd_touch_handle_t g_tp = nullptr;
ew_touch_backoff g_backoff;  // 讀失敗時的退避與 log 降頻（touch_backoff.h）
ew_touch_stream g_ts;  // 按下／放開去彈跳＋down／move／up／tap 整理（touch_stream.h，內含 touch_debounce.h）
int g_last_x = 0;
int g_last_y = 0;
// 觸控喚醒的接觸：0＝沒有；1＝等第一次讀；2＝第一次讀過了（記下時間）。見 touch_arm_wake_swallow。
int g_wake_swallow = 0;
uint32_t g_wake_first_ms = 0;
constexpr uint32_t kWakeGraceMs = 300;
// 接觸開始時記一行原始座標（前 kRawLogFirst 次每次都記，之後只記「原始座標超出面板範圍、被夾進去」的，每 5 秒最多一行）。
// 原始 x（0..639）、y（0..171）；四角各點一次就能確認每個軸有沒有鏡射（board_rotate.hpp 的 scene_from_touch_raw）。
constexpr int kRawLogFirst = 30;
int g_raw_logged = 0;
uint32_t g_raw_clamp_log_ms = 0;
bool g_prev_contact = false;

// 觸控晶片原始座標 (tx, ty) → 場景 (x, y)：和 display 用同一份旋轉（board_rotate.hpp，x 沿 640 長邊、y 沿 172 短邊，所以內部有交換）。
// 2026-11-19 以前這裡手寫反解，kRotation=0 時用的其實是方向 1 的公式，左右上下全反（x 變成 ty 而不是 639-ty）；
// 2026-11-21 又發現原始軸本身和假設的相反（Hub trace 的觸控全是 y＝171），改用 scene_from_touch_raw。
void to_scene(int tx, int ty, int *x, int *y) { scene_from_touch_raw<kRotation>(tx, ty, x, y); }

uint32_t now_ms() { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

// 觸控讀失敗時，IDF 的 I2C 面板 IO 與 AXS15231B 驅動各印一行 E（每次讀一對）。退避把次數降到每 5 秒一次，
// 仍然會洗版：失敗期間把這兩個 tag 關掉，改由我們自己的 log（每分鐘最多一行，帶累計次數）說話；讀成功再還原。
// 這兩個 tag 在失敗期間也不會報面板的錯，但畫面送出失敗有 board_display 自己的 ESP_LOGE，不靠它們。
constexpr const char *kQuietTags[] = {"lcd_panel.io.i2c", "lcd_panel.axs15231b"};

void set_driver_logs(esp_log_level_t level) {
  for (const char *t : kQuietTags) {
    esp_log_level_set(t, level);
  }
}

}  // namespace

bool touch_init() {
  i2c_master_bus_handle_t bus = nullptr;
  i2c_master_bus_config_t bus_cfg = {};
  bus_cfg.i2c_port = I2C_NUM_1;  // 系統匯流排（47/48，TCA9554 等）佔 I2C_NUM_0；觸控是獨立的第二條（V2 官方 i2c_bsp.c 同）
  bus_cfg.sda_io_num = kSda;
  bus_cfg.scl_io_num = kScl;
  bus_cfg.clk_source = I2C_CLK_SRC_DEFAULT;
  bus_cfg.glitch_ignore_cnt = 7;
  bus_cfg.flags.enable_internal_pullup = true;
  if (i2c_new_master_bus(&bus_cfg, &bus) != ESP_OK) {
    ESP_LOGE(kTag, "i2c bus failed");
    return false;
  }
  ew_tb_init(&g_backoff);
  ew_ts_init(&g_ts);
  esp_lcd_panel_io_handle_t io = nullptr;
  // IDF 5.5 的 i2c_master 驅動要求每個裝置自己給 scl_speed_hz（0 會被 i2c_master_bus_add_device 以
  // "invalid scl frequency" 拒絕，2026-11-19 開機 log）；舊的 ESP_LCD_TOUCH_IO_I2C_AXS15231B_CONFIG() 沒填。
  // 300 kHz：Waveshare 官方範例（Arduino/10_LVGL_V9_Test/src/i2c_bsp/i2c_bsp.c）的觸控匯流排值（之前用 Espressif test_apps 的 400 kHz）。
  // 匯流排同官方：enable_internal_pullup＝true、glitch_ignore_cnt＝7（下面 bus_cfg）。
  // 驅動 1.0.1 的 _CONFIG_EX 巨集參數名和欄位名都叫 scl_speed_hz，展開成 ".kI2cHz = kI2cHz" 編不過（2.x 才修），
  // 所以用不帶速度的 _CONFIG()，速度自己填，結果和 2.x 的 _CONFIG_EX(kI2cHz) 一樣。
  esp_lcd_panel_io_i2c_config_t io_cfg = ESP_LCD_TOUCH_IO_I2C_AXS15231B_CONFIG();
  io_cfg.scl_speed_hz = kI2cHz;
  io_cfg.dev_addr = kAddr;
  if (esp_lcd_new_panel_io_i2c(bus, &io_cfg, &io) != ESP_OK) {
    ESP_LOGE(kTag, "touch io failed");
    return false;
  }
  esp_lcd_touch_config_t tp_cfg = {};
  tp_cfg.x_max = 172;
  tp_cfg.y_max = 640;
  tp_cfg.rst_gpio_num = GPIO_NUM_NC;
  tp_cfg.int_gpio_num = GPIO_NUM_NC;
  if (esp_lcd_touch_new_i2c_axs15231b(io, &tp_cfg, &g_tp) != ESP_OK) {
    ESP_LOGE(kTag, "touch driver failed");
    return false;
  }
  return true;
}

void touch_swallow_contact() { ew_ts_swallow(&g_ts); }

void touch_arm_wake_swallow() { g_wake_swallow = 1; }

bool touch_poll(int *kind, int *x, int *y, bool *swallowed) {
  uint16_t tx = 0, ty = 0, strength = 0;
  uint8_t count = 0;

  if (g_tp == nullptr || kind == nullptr || x == nullptr || y == nullptr) {
    return false;
  }
  const uint32_t now = now_ms();
  if (!ew_tb_due(&g_backoff, now)) {
    return false;
  }
  esp_err_t err = esp_lcd_touch_read_data(g_tp);
  if (err != ESP_OK) {
    if (ew_tb_fail(&g_backoff, now)) {
      ESP_LOGW(kTag, "touch read failed: %s (%u failures in a row, retry every %u ms; sda=%d scl=%d addr=0x%02x)",
               esp_err_to_name(err), static_cast<unsigned>(g_backoff.fails), static_cast<unsigned>(g_backoff.interval_ms),
               kTouchSda, kTouchScl, kAddr);
    }
    set_driver_logs(ESP_LOG_NONE);
    return false;
  }
  if (uint32_t n = ew_tb_ok(&g_backoff)) {
    set_driver_logs(ESP_LOG_INFO);
    ESP_LOGI(kTag, "touch read recovered after %u failures", static_cast<unsigned>(n));
  }
  const bool contact = esp_lcd_touch_get_coordinates(g_tp, &tx, &ty, &strength, &count, 1) && count != 0;
  int sx = 0, sy = 0;
  if (contact) {
    g_last_x = tx;
    g_last_y = ty;
    to_scene(g_last_x, g_last_y, &sx, &sy);
    if (!g_prev_contact) {
      const bool clamped = tx > kPanelH - 1 || ty > kPanelW - 1;   // 原始 x 沿 640、y 沿 172
      if (g_raw_logged < kRawLogFirst || (clamped && static_cast<uint32_t>(now - g_raw_clamp_log_ms) >= 5000u)) {
        ESP_LOGI(kTag, "contact raw x=%u y=%u -> scene (%d,%d)%s", static_cast<unsigned>(tx), static_cast<unsigned>(ty), sx, sy,
                 clamped ? " [raw out of panel range, clamped]" : "");
        ++g_raw_logged;
        if (clamped) {
          g_raw_clamp_log_ms = now;
        }
      }
    }
  }
  g_prev_contact = contact;
  if (g_wake_swallow == 1) {
    g_wake_swallow = 2;
    g_wake_first_ms = now;
  }
  if (g_wake_swallow == 2 && !contact && static_cast<uint32_t>(now - g_wake_first_ms) >= kWakeGraceMs) {
    g_wake_swallow = 0;  // 叫醒的手指早就放開了
  }
  // 這裡不直接看「這一次有沒有點」：去彈跳（touch_debounce.h）和 down／move 節流、tap 判定（touch_stream.h）都在純函式裡，
  // 有點算按下、沒點要連續一小段時間才算放開，抖動的觸控不會變成一串 down／up。
  ew_ts_event ev;
  if (!ew_ts_poll(&g_ts, contact ? 1 : 0, sx, sy, now, &ev)) {
    return false;
  }
  bool wake_contact = false;
  if (g_wake_swallow != 0 && ev.kind == EW_TS_DOWN) {
    ew_ts_swallow(&g_ts);  // 叫醒的那次接觸：整段吃掉（它的 move、tap 不報，up 帶 swallowed）；這個 down 也只給喚醒判斷用
    g_wake_swallow = 0;
    wake_contact = true;
  }
  *kind = ev.kind;
  *x = ev.x;
  *y = ev.y;
  if (swallowed != nullptr) {
    *swallowed = ev.swallowed != 0 || wake_contact;
  }
  return true;
}

bool touch_contact_now() {
  uint16_t tx = 0, ty = 0, strength = 0;
  uint8_t count = 0;
  if (g_tp == nullptr || esp_lcd_touch_read_data(g_tp) != ESP_OK) {
    return false;
  }
  return esp_lcd_touch_get_coordinates(g_tp, &tx, &ty, &strength, &count, 1) && count != 0;
}

}  // namespace board
