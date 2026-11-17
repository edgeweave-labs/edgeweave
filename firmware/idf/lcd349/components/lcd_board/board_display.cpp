// 3.49 觸控 LCD 的面板：AXS15231B，QSPI（SPI3_HOST，40MHz），驅動走 Component Manager 的官方包。
// 腳位與行為的來源見 SOURCE.md（aiken 的 V2 pinout＋Waveshare 文件）。
// EdgeWeave 場景 640×172 → 面板原生 172×640：這裡轉 90 度（kRotation 選邊，B 段讀回畫面確認）。
// 背光不驅動（V2 出廠就是亮的，推錯腳位反而黑屏）；TCA9554 一律不碰（EXIO1 會殺背光）。
#include "board_display.hpp"
#include "board_backlight.hpp"

#include <cstring>

#include "driver/gpio.h"
#include "esp_heap_caps.h"
#include "esp_lcd_panel_io.h"
#include "esp_lcd_panel_ops.h"
#include "esp_lcd_axs15231b.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

namespace board {
namespace {

constexpr const char *kTag = "lcd";
// V2 pinout（aiken user_config.h）：QSPI CS=9、PCLK=10、D0-D3=11-14；RESET 用 GPIO21 手動脈衝；TE 不用。
constexpr gpio_num_t kCs = GPIO_NUM_9;
constexpr gpio_num_t kSck = GPIO_NUM_10;
constexpr gpio_num_t kD0 = GPIO_NUM_11;
constexpr gpio_num_t kD1 = GPIO_NUM_12;
constexpr gpio_num_t kD2 = GPIO_NUM_13;
constexpr gpio_num_t kD3 = GPIO_NUM_14;
constexpr gpio_num_t kRst = GPIO_NUM_21;
constexpr uint32_t kPclkHz = 40 * 1000 * 1000;

esp_lcd_panel_handle_t g_panel = nullptr;
uint16_t *g_rgb = nullptr;  // 172×640 RGB565，PSRAM
bool g_on = false;
uint32_t g_last_active = 0;

// 具名色 → RGB565（和 boards/*.toml 的 [colors] 對齊）。
uint16_t rgb565(uint8_t r, uint8_t g, uint8_t b) {
  return static_cast<uint16_t>(((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3));
}

uint16_t color_of(const char *name) {
  if (!strcmp(name, "black")) return rgb565(0x00, 0x00, 0x00);
  if (!strcmp(name, "red")) return rgb565(0xD0, 0x00, 0x00);
  if (!strcmp(name, "yellow")) return rgb565(0xF0, 0xD0, 0x00);
  if (!strcmp(name, "green")) return rgb565(0x00, 0xA0, 0x00);
  if (!strcmp(name, "blue")) return rgb565(0x00, 0x50, 0xE0);
  if (!strcmp(name, "gray")) return rgb565(0x80, 0x80, 0x80);
  return rgb565(0xFF, 0xFF, 0xFF);  // white（預設）
}

void pulse_reset() {
  gpio_config_t io = {};
  io.mode = GPIO_MODE_OUTPUT;
  io.pin_bit_mask = 1ULL << kRst;
  gpio_config(&io);
  gpio_set_level(kRst, 0);
  vTaskDelay(pdMS_TO_TICKS(20));
  gpio_set_level(kRst, 1);
  vTaskDelay(pdMS_TO_TICKS(300));  // aiken 的前置延遲：太早初始化面板不理人
}

}  // namespace

bool display_init() {
  backlight_init();  // no-op（V2 不驅動背光，見標頭註解）
  pulse_reset();

  spi_bus_config_t bus = {};
  bus.sclk_io_num = kSck;
  bus.data0_io_num = kD0;
  bus.data1_io_num = kD1;
  bus.data2_io_num = kD2;
  bus.data3_io_num = kD3;
  bus.max_transfer_sz = kPanelW * kPanelH * sizeof(uint16_t);
  if (spi_bus_initialize(SPI3_HOST, &bus, SPI_DMA_CH_AUTO) != ESP_OK) {
    ESP_LOGE(kTag, "spi bus init failed");
    return false;
  }
  esp_lcd_panel_io_handle_t io = nullptr;
  esp_lcd_panel_io_spi_config_t io_cfg = AXS15231B_PANEL_IO_QSPI_CONFIG(
      kCs, nullptr, nullptr);
  if (esp_lcd_new_panel_io_spi((esp_lcd_spi_bus_handle_t)SPI3_HOST, &io_cfg, &io) != ESP_OK) {
    ESP_LOGE(kTag, "panel io failed");
    return false;
  }
  axs15231b_vendor_config_t vendor = {};
  vendor.flags.use_qspi_interface = 1;
  esp_lcd_panel_dev_config_t panel_cfg = {};
  panel_cfg.reset_gpio_num = GPIO_NUM_NC;  // 已經手動脈衝過了
  panel_cfg.rgb_ele_order = LCD_RGB_ELEMENT_ORDER_RGB;
  panel_cfg.bits_per_pixel = 16;
  panel_cfg.vendor_config = &vendor;
  if (esp_lcd_new_panel_axs15231b(io, &panel_cfg, &g_panel) != ESP_OK) {
    ESP_LOGE(kTag, "panel install failed");
    return false;
  }
  if (esp_lcd_panel_reset(g_panel) != ESP_OK || esp_lcd_panel_init(g_panel) != ESP_OK) {
    ESP_LOGE(kTag, "panel init failed");
    return false;
  }
  g_rgb = static_cast<uint16_t *>(heap_caps_malloc(kPanelW * kPanelH * sizeof(uint16_t), MALLOC_CAP_SPIRAM));
  if (g_rgb == nullptr) {
    ESP_LOGE(kTag, "no PSRAM for the frame buffer");
    return false;
  }
  display_on();
  return true;
}

void display_on() {
  if (g_panel != nullptr && !g_on) {
    esp_lcd_panel_disp_on_off(g_panel, true);
    g_on = true;
  }
  display_mark_activity();
}

void display_off() {
  if (g_panel != nullptr && g_on) {
    esp_lcd_panel_disp_on_off(g_panel, false);
    g_on = false;
  }
}

bool display_is_on() { return g_on; }

void display_mark_activity() { g_last_active = static_cast<uint32_t>(esp_timer_get_time() / 1000); }

void display_idle_check(uint32_t now_ms) {
  if (g_on && now_ms - g_last_active >= kIdleTimeoutMs) {
    ESP_LOGI(kTag, "idle %u ms, display off", static_cast<unsigned>(now_ms - g_last_active));
    display_off();
  }
}

bool display_present_indexed(const uint8_t *fb, int w, int h, const char *const *palette, int palette_count) {
  if (g_panel == nullptr || g_rgb == nullptr || fb == nullptr) {
    return false;
  }
  if (w != kSceneW || h != kSceneH) {
    return false;
  }
  uint16_t cmap[16] = {};
  for (int i = 0; i < palette_count && i < 16; ++i) {
    cmap[i] = color_of(palette[i]);
  }
  // 轉 90 度＋查表（kRotation=0：panel(col,row) = scene(W-1-row, col)；=1：反向，B 段選）。
  for (int r = 0; r < kPanelH; ++r) {
    for (int c = 0; c < kPanelW; ++c) {
      int sx, sy;
      if (kRotation == 0) {
        sx = kSceneW - 1 - r;
        sy = c;
      } else {
        sx = r;
        sy = kSceneH - 1 - c;
      }
      g_rgb[r * kPanelW + c] = cmap[fb[sy * kSceneW + sx] & 15];
    }
  }
  display_on();  // 有新畫面＝有動靜：先確保開著
  return esp_lcd_panel_draw_bitmap(g_panel, 0, 0, kPanelW, kPanelH, g_rgb) == ESP_OK;
}

}  // namespace board
