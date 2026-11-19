// 3.49 觸控 LCD 的面板：AXS15231B，QSPI（SPI3_HOST，40MHz），驅動走 Component Manager 的官方包。
// 腳位與行為的來源見 SOURCE.md（aiken 的 V2 pinout＋Waveshare 文件）。
// EdgeWeave 場景 640×172 → 面板原生 172×640：這裡轉 90 度（kRotation 選邊，B 段讀回畫面確認）。
// 背光由 board_backlight 驅動 GPIO8（低電位有效；DISPOFF 關不掉背光，所以 display_off／on 要一起動它）；TCA9554 一律不碰（EXIO1 會殺背光）。
#include "board_display.hpp"
#include "board_backlight.hpp"
#include "board_i2c.hpp"
#include "board_panel_read.hpp"
#include "board_rotate.hpp"

#include <cstring>

#include "driver/gpio.h"
#include "esp_attr.h"
#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_lcd_panel_io.h"
#include "esp_lcd_panel_ops.h"
#include "esp_lcd_axs15231b.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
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
constexpr uint32_t kReadPclkHz = 5 * 1000 * 1000;  // 資料手冊 §5.4.4：讀取時脈週期 ≥150 ns（≈6.6 MHz 以下）；留餘裕用 5 MHz

// 畫面分條送（2026-11-19 SPI "queue color failed" 的修法，原因見 display_present_indexed）：
// 每條 kStripRows 行、兩塊內部 DMA RAM 輪流用（一塊在送、另一塊在轉換下一條），不再從 PSRAM 一次丟 215 KB。
constexpr int kStripRows = 40;
constexpr int kStripBuffers = 2;
constexpr size_t kStripBytes = static_cast<size_t>(kPanelW) * kStripRows * sizeof(uint16_t);
static_assert(kPanelH % kStripRows == 0, "strips must tile the panel");

esp_lcd_panel_handle_t g_panel = nullptr;
uint16_t *g_strip[kStripBuffers] = {nullptr, nullptr};  // 內部 DMA RAM，每塊 kStripBytes
SemaphoreHandle_t g_free = nullptr;                     // 計數號誌：還沒被 DMA 佔住的條緩衝數
bool g_on = false;
uint32_t g_last_active = 0;
uint32_t g_off_at = 0;  // display_off 發生的時間（毫秒）；亮著時沒意義

// SPI 傳完一條（ISR 內）：還一塊緩衝。每條都是單一 chunk，所以每條剛好回呼一次。
bool IRAM_ATTR on_strip_done(esp_lcd_panel_io_handle_t, esp_lcd_panel_io_event_data_t *, void *) {
  BaseType_t woken = pdFALSE;
  xSemaphoreGiveFromISR(g_free, &woken);
  return woken == pdTRUE;
}

// 面板的初始化：只要「離開睡眠」和「開顯示」。不能用驅動內建的預設序列——那一份是別款面板的整套暫存器設定，
// 結尾還是 0x22（ALL PIXELS OFF，所有像素強制全黑，之後沒有人解除），面板收到再多像素也是黑的
// （2026-11-19 owner 回報實體面板什麼都沒顯示；顯示讀回只讀了 framebuffer，面板從來沒驗過）。
// Waveshare 官方 3.49 範例（Examples/ESP-IDF/10_LVGL_V9_Test）和 aiken 實際跑得動的 kids-calendar 都是這兩條，延遲各 100 ms。
const uint8_t kNoParam[] = {0x00};
const axs15231b_lcd_init_cmd_t kInitCmds[] = {
    {0x11, kNoParam, 0, 100},  // SLPOUT
    {0x29, kNoParam, 0, 100},  // DISPON
};

// 具名色 → RGB565（和 boards/*.toml 的 [colors] 對齊）。QSPI 面板要高位元組在前（big-endian），ESP32 是 little-endian，
// 所以存進去的值先交換位元組（官方範例在 flush 裡用 lv_draw_sw_rgb565_swap 做同一件事；沒交換的話黑白看起來對、其他顏色全錯）。
uint16_t rgb565(uint8_t r, uint8_t g, uint8_t b) {
  uint16_t v = static_cast<uint16_t>(((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3));
  return static_cast<uint16_t>((v << 8) | (v >> 8));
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

// 建 panel io＋面板物件（不送任何指令）。pclk 決定這個 io 的 SPI 時脈：開機診斷用 kReadPclkHz，正常送畫面用 kPclkHz。
bool make_panel(uint32_t pclk_hz, esp_lcd_panel_io_color_trans_done_cb_t on_done, esp_lcd_panel_io_handle_t *io,
                esp_lcd_panel_handle_t *panel) {
  esp_lcd_panel_io_spi_config_t io_cfg = AXS15231B_PANEL_IO_QSPI_CONFIG(kCs, on_done, nullptr);
  io_cfg.pclk_hz = pclk_hz;
  if (esp_lcd_new_panel_io_spi((esp_lcd_spi_bus_handle_t)SPI3_HOST, &io_cfg, io) != ESP_OK) {
    ESP_LOGE(kTag, "panel io failed");
    return false;
  }
  axs15231b_vendor_config_t vendor = {};
  vendor.flags.use_qspi_interface = 1;
  vendor.init_cmds = kInitCmds;
  vendor.init_cmds_size = sizeof(kInitCmds) / sizeof(kInitCmds[0]);
  esp_lcd_panel_dev_config_t panel_cfg = {};
  panel_cfg.reset_gpio_num = GPIO_NUM_NC;  // 已經手動脈衝過了
  panel_cfg.rgb_ele_order = LCD_RGB_ELEMENT_ORDER_RGB;
  panel_cfg.bits_per_pixel = 16;
  panel_cfg.vendor_config = &vendor;
  if (esp_lcd_new_panel_axs15231b(*io, &panel_cfg, panel) != ESP_OK) {
    ESP_LOGE(kTag, "panel install failed");
    return false;
  }
  return true;
}

// 官方硬體重置時序（Waveshare/aiken Examples/Arduino/10_LVGL_V9_Test 的 lvgl_port.c）：RST 先拉高 30 ms → 拉低 250 ms → 拉高 30 ms，
// 再 esp_lcd_panel_init。之後補到資料手冊 §4.1.2 的 200 ms（重置釋放後至少 200 ms 觸控／晶片才就緒；官方只等 30 ms 就送 SLPOUT）。
// 重置寬度資料手冊只要 5 ms 以上，250 ms 遠超過；舊寫法（拉低 20 ms → 拉高 300 ms）少了開頭的「先拉高」，其餘等價但已對齊官方。
constexpr uint32_t kRstHighBeforeMs = 30;
constexpr uint32_t kRstLowMs = 250;
constexpr uint32_t kRstHighAfterMs = 30;
constexpr uint32_t kChipReadyMs = 200;

void pulse_reset() {
  gpio_set_level(kRst, 1);  // 先把輸出暫存器設成高再開輸出，不要在開輸出的瞬間掉到低
  gpio_config_t io = {};
  io.mode = GPIO_MODE_OUTPUT;
  io.pin_bit_mask = 1ULL << kRst;
  gpio_config(&io);
  gpio_set_level(kRst, 1);
  vTaskDelay(pdMS_TO_TICKS(kRstHighBeforeMs));
  gpio_set_level(kRst, 0);
  vTaskDelay(pdMS_TO_TICKS(kRstLowMs));
  gpio_set_level(kRst, 1);
  vTaskDelay(pdMS_TO_TICKS(kRstHighAfterMs));
  vTaskDelay(pdMS_TO_TICKS(kChipReadyMs - kRstHighAfterMs));
}

}  // namespace

bool display_init() {
  backlight_init();  // GPIO8 LEDC，初始全亮（從深睡醒來會先解除 hold），見 board_backlight.hpp
  // 觸控診斷：AXS15231B 是 TDDI，觸控和顯示共用一條 RSTN（GPIO21）。逐階段探測觸控位址 0x3B 有沒有 ACK，
  // 看它是哪一步消失／出現（2026-11-19 真機：整段開機之後 0x3B 都沒人回）。只讀、幾毫秒；只有最後一個階段會等。
  i2c_probe_touch("boot", 0);  // 還沒碰 RSTN：晶片從上電以來的狀態
  pulse_reset();
  i2c_probe_touch("after-gpio21-reset", 0);  // 官方時序的硬體重置＋釋放後 200 ms（資料手冊 §4.1.2：重置後至少 200 ms 才開始回應）

  spi_bus_config_t bus = {};
  bus.sclk_io_num = kSck;
  bus.data0_io_num = kD0;
  bus.data1_io_num = kD1;
  bus.data2_io_num = kD2;
  bus.data3_io_num = kD3;
  bus.max_transfer_sz = kStripBytes;  // 一次最多送一條（見 kStripRows）
  if (spi_bus_initialize(SPI3_HOST, &bus, SPI_DMA_CH_AUTO) != ESP_OK) {
    ESP_LOGE(kTag, "spi bus init failed");
    return false;
  }
  g_free = xSemaphoreCreateCounting(kStripBuffers, kStripBuffers);
  for (auto &b : g_strip) {
    b = static_cast<uint16_t *>(heap_caps_malloc(kStripBytes, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL));
  }
  if (g_free == nullptr || g_strip[0] == nullptr || g_strip[1] == nullptr) {
    ESP_LOGE(kTag, "no DMA RAM for the strip buffers");
    return false;
  }
  // 開機先用低速 IO（5 MHz）：初始化＋讀回診斷（資料手冊 §5.4.4 讀取時脈週期要 ≥150 ns，40 MHz 讀不到）；
  // 診斷完把它拆掉，重建成 40 MHz 的寫入 IO（面板的狀態在晶片裡，不用重新初始化）。
  esp_lcd_panel_io_handle_t io = nullptr;
  if (!make_panel(kReadPclkHz, nullptr, &io, &g_panel)) {
    return false;
  }
  panel_readback(io, "after-reset");  // 還沒送任何指令：晶片重置後的預設狀態（RDDPM 預期 sleep in）
  // 不呼叫 esp_lcd_panel_reset：reset_gpio_num 是 NC，它會改送 SWRESET(0x01)，而資料手冊 §3.2.2.30 說 SWRESET 預設可能連觸控一起重置。
  // 官方範例（Arduino/10_LVGL_V9_Test/lvgl_port.c）硬體重置後直接 esp_lcd_panel_init，這裡一樣（2026-11-19 實測 0x3B 在 SWRESET 前後都 NACK，
  // SWRESET 不是原因，也就不留這個多餘的風險）。
  if (esp_lcd_panel_init(g_panel) != ESP_OK) {
    ESP_LOGE(kTag, "panel init failed");
    return false;
  }
  i2c_probe_touch("after-panel-init", 0);
  panel_readback(io, "after-init");  // SLPOUT＋DISPON 之後：RDDPM 預期 sleep out＋display on；全 0x00／0xFF＝晶片沒回應
  esp_lcd_panel_del(g_panel);
  g_panel = nullptr;
  esp_lcd_panel_io_del(io);
  if (!make_panel(kPclkHz, on_strip_done, &io, &g_panel)) {
    return false;
  }
  display_on();
  return true;
}

void display_on() {
  if (g_panel != nullptr && !g_on) {
    esp_lcd_panel_disp_on_off(g_panel, true);  // 先 DISPON 再開背光：不要亮出一片沒內容的面板
    backlight_on();
    g_on = true;
  }
  display_mark_activity();
}

void display_off() {
  if (g_panel != nullptr && g_on) {
    backlight_off();                             // 先關背光（DISPOFF 管不到背光，只送 DISPOFF 面板看起來還是亮的），再 DISPOFF
    esp_lcd_panel_disp_on_off(g_panel, false);   // 面板本身一個 SPI 指令；背光是 GPIO8 的 LEDC，不碰電源、時脈、PM，和 USB 無關
    g_on = false;
    g_off_at = static_cast<uint32_t>(esp_timer_get_time() / 1000);
  }
}

bool display_is_on() { return g_on; }

int32_t display_off_age_ms(uint32_t now_ms) { return g_on ? -1 : static_cast<int32_t>(now_ms - g_off_at); }

void display_mark_activity() { g_last_active = static_cast<uint32_t>(esp_timer_get_time() / 1000); }

void display_idle_check(uint32_t now_ms) {
  if (g_on && now_ms - g_last_active >= kIdleTimeoutMs) {
    ESP_LOGI(kTag, "idle %u ms, display off", static_cast<unsigned>(now_ms - g_last_active));
    display_off();
  }
}

// 等所有條都送完（回收全部緩衝再還回去）。present 結束前呼叫：回傳＝這一幀已經在面板上，之後可以放心關螢幕／睡覺。
static bool wait_idle() {
  for (int i = 0; i < kStripBuffers; ++i) {
    if (xSemaphoreTake(g_free, pdMS_TO_TICKS(1000)) != pdTRUE) {
      for (int j = 0; j < i; ++j) xSemaphoreGive(g_free);
      return false;
    }
  }
  for (int i = 0; i < kStripBuffers; ++i) xSemaphoreGive(g_free);
  return true;
}

// 2026-11-19 真機偶發 "panel_io_spi_tx_color: spi transmit (queue) color failed"。讀 IDF 5.5 的 spi_master／panel io 後
// 舊寫法有三個會讓 queue 失敗或畫面被改的地方，這裡一起拿掉（原因是讀碼推論，真機驗證看 log 有沒有再出現）：
//  1. 整幀 215 KB 從 PSRAM 一次排進 SPI 佇列，要靠 PSRAM DMA＋一條 54 段的描述鏈；DMA 前置緩衝配不到就是 ESP_ERR_NO_MEM。
//  2. draw_bitmap 只是「排進佇列」就回來，DMA 還在讀 g_rgb 時，下一幀的轉換就在改同一塊記憶體（畫面撕裂，
//     而且 wifi 停掉／display_off 這些在 DMA 還沒完時進來的命令會和佇列互卡）。
//  3. 沒有 on_color_trans_done，沒人知道這一幀什麼時候真的送完。
// 現在：每條 40 行（13.8 KB）轉進內部 DMA RAM、排進佇列，兩塊輪流；收條完成回呼還緩衝，函式回來前等全部送完。
// 失敗時把錯誤碼印出來（下次真機看這一行就知道真正的原因）。
bool display_present_indexed(const uint8_t *fb, int w, int h, const char *const *palette, int palette_count) {
  if (g_panel == nullptr || g_strip[0] == nullptr || fb == nullptr) {
    return false;
  }
  if (w != kSceneW || h != kSceneH) {
    return false;
  }
  uint16_t cmap[16] = {};
  for (int i = 0; i < palette_count && i < 16; ++i) {
    cmap[i] = color_of(palette[i]);
  }
  display_on();  // 有新畫面＝有動靜：先確保開著
  if (!wait_idle()) {  // 上一幀還沒送完（不該發生）：不要疊上去
    ESP_LOGE(kTag, "present: previous frame still in flight");
    return false;
  }
  bool ok = true;
  int buf = 0;
  for (int r0 = 0; r0 < kPanelH && ok; r0 += kStripRows) {
    if (xSemaphoreTake(g_free, pdMS_TO_TICKS(1000)) != pdTRUE) {
      ESP_LOGE(kTag, "present: strip buffer never came back (row %d)", r0);
      ok = false;
      break;
    }
    uint16_t *out = g_strip[buf];
    for (int r = 0; r < kStripRows; ++r) {
      for (int c = 0; c < kPanelW; ++c) {
        int sx, sy;
        panel_to_scene<kRotation>(c, r0 + r, &sx, &sy);
        out[r * kPanelW + c] = cmap[fb[sy * kSceneW + sx] & 15];
      }
    }
    esp_err_t e = esp_lcd_panel_draw_bitmap(g_panel, 0, r0, kPanelW, r0 + kStripRows, out);
    if (e != ESP_OK) {
      ESP_LOGE(kTag, "present: draw strip at row %d failed: %s", r0, esp_err_to_name(e));
      xSemaphoreGive(g_free);  // 這條沒排進去，不會有完成回呼：自己還
      ok = false;
      break;
    }
    buf = (buf + 1) % kStripBuffers;
  }
  if (!wait_idle()) {
    ESP_LOGE(kTag, "present: frame did not finish within 1 s");
    ok = false;
  }
  return ok;
}

}  // namespace board
