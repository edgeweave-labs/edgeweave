// 觸控：AXS15231B 內建觸控走 I2C（位址 0x3B），用官方 esp_lcd_touch 的 axs15231b 驅動輪詢。
// INT 腳經過 TCA9554（EXIO0）且官方範例也不用，這裡不接中斷：每次 poll 讀一次。
// 觸控座標是面板原生座標（172×640），這裡對回場景座標（640×172，和 display 的旋轉一致，B 段點了驗）。
#include "board_touch.hpp"

#include "board_display.hpp"
#include "board_i2c.hpp"
#include "driver/i2c_master.h"
#include "esp_lcd_axs15231b.h"
#include "esp_lcd_panel_io.h"
#include "esp_lcd_touch.h"
#include "esp_log.h"

namespace board {
namespace {

constexpr const char *kTag = "touch";
constexpr gpio_num_t kSda = GPIO_NUM_17;
constexpr gpio_num_t kScl = GPIO_NUM_18;
constexpr uint8_t kAddr = 0x3B;

esp_lcd_touch_handle_t g_tp = nullptr;
bool g_was_down = false;
int g_last_x = 0;
int g_last_y = 0;

// 面板原生 (tx, ty) → 場景 (x, y)。和 display 的 kRotation 對應：
// kRotation=0 時 display 是 scene(W-1-row, col)，反解回來就是 x=touch_y、y=171-touch_x。
void to_scene(int tx, int ty, int *x, int *y) {
  if (kRotation == 0) {
    *x = ty;
    *y = 171 - tx;
  } else {
    *x = 639 - ty;
    *y = tx;
  }
  if (*x < 0) *x = 0;
  if (*y < 0) *y = 0;
  if (*x > 639) *x = 639;
  if (*y > 171) *y = 171;
}

}  // namespace

bool touch_init() {
  i2c_master_bus_handle_t bus = nullptr;
  i2c_master_bus_config_t bus_cfg = {};
  bus_cfg.i2c_port = I2C_NUM_0;
  bus_cfg.sda_io_num = kSda;
  bus_cfg.scl_io_num = kScl;
  bus_cfg.clk_source = I2C_CLK_SRC_DEFAULT;
  bus_cfg.glitch_ignore_cnt = 7;
  bus_cfg.flags.enable_internal_pullup = true;
  if (i2c_new_master_bus(&bus_cfg, &bus) != ESP_OK) {
    ESP_LOGE(kTag, "i2c bus failed");
    return false;
  }
  esp_lcd_panel_io_handle_t io = nullptr;
  esp_lcd_panel_io_i2c_config_t io_cfg = ESP_LCD_TOUCH_IO_I2C_AXS15231B_CONFIG();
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

bool touch_poll(int *kind, int *x, int *y) {
  uint16_t tx = 0, ty = 0, strength = 0;
  uint8_t count = 0;

  if (g_tp == nullptr || kind == nullptr || x == nullptr || y == nullptr) {
    return false;
  }
  if (esp_lcd_touch_read_data(g_tp) != ESP_OK) {
    return false;
  }
  if (!esp_lcd_touch_get_coordinates(g_tp, &tx, &ty, &strength, &count, 1) || count == 0) {
    if (g_was_down) {  // 手指離開：報 up，app 用不到但語意完整
      g_was_down = false;
      to_scene(g_last_x, g_last_y, x, y);
      *kind = 4;
      return true;
    }
    return false;
  }
  g_last_x = tx;
  g_last_y = ty;
  if (!g_was_down) {  // 按下的邊緣：報一次 tap（Touch Bar 的鍵只要這個）
    g_was_down = true;
    to_scene(tx, ty, x, y);
    *kind = 1;
    return true;
  }
  return false;
}

}  // namespace board
