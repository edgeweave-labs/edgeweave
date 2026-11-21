// 3.49 觸控 LCD（V2）的面板：AXS15231B，QSPI（SPI3_HOST，40MHz），驅動走 Component Manager 的官方包。
// 腳位與開機流程以 V2 官方 ESP-IDF/11_FactoryProgram（user_config.h、main.cpp）為準，owner 在這塊板子上實測過的
// edgeweave-labs/esp32-s3-touch-lcd-3.49 交叉核對；出處與撤回紀錄見 SOURCE.md。
// 開機順序：GPIO42 拉低並交給 LEDC → QSPI 匯流排與面板物件 → TCA9554 EXIO5 重置（高 30／低 250／高 30 ms）→ esp_lcd_panel_init
// （只送 0x11、0x29，各 100 ms）→ 清成黑 → 背光（BL_EN）。重置腳不是 GPIO，是擴充器的 EXIO5。
// EdgeWeave 場景 640×172 → 面板原生 172×640：這裡轉 90 度（kRotation 選邊，B 段讀回畫面確認）。
// 開機背光亮起後先畫 3 秒 R/G/B/W 測試圖（走和 present 同一條送法），用來分辨「面板驅動壞」和「正式畫面沒送到」。
// 亮滅是 BL_EN 的 on/off、亮度是 GPIO42 的 LEDC（board_backlight）；display_off 先關背光再 DISPOFF，display_on 先 DISPON 再開背光。
#include "board_display.hpp"
#include "board_backlight.hpp"
#include "board_expander.hpp"
#include "board_i2c.hpp"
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
// V2 官方 user_config.h：QSPI CS=9、PCLK=10、D0-D3=11-14；TE=GPIO21（不用）；RST=-1（重置在 TCA9554 EXIO5）。
// 數值對應 boards/*.toml 的 [pins.lcd]，tests/test_v2_bringup.py 核對。
constexpr gpio_num_t kCs = GPIO_NUM_9;
constexpr gpio_num_t kSck = GPIO_NUM_10;
constexpr gpio_num_t kD0 = GPIO_NUM_11;
constexpr gpio_num_t kD1 = GPIO_NUM_12;
constexpr gpio_num_t kD2 = GPIO_NUM_13;
constexpr gpio_num_t kD3 = GPIO_NUM_14;
constexpr uint32_t kPclkHz = 40 * 1000 * 1000;

// 畫面分條送，每條全寬、由上而下連續：和 V2 官方 flush 一樣是 64 行一條（LVGL_DMA_BUFF_LEN = 172*64*2），
// 一塊內部 DMA RAM，上一條送完才轉換下一條（不再從 PSRAM 一次丟 215 KB；2026-11-19 SPI "queue color failed" 的修法，原因見 display_present_indexed）。
constexpr int kStripRows = 64;
constexpr int kStripBuffers = 1;
constexpr size_t kStripBytes = static_cast<size_t>(kPanelW) * kStripRows * sizeof(uint16_t);
static_assert(kPanelH % kStripRows == 0, "strips must tile the panel");

// 色表（palette 索引 → RGB565）最多這麼多色；2 的次方，索引用遮罩防越界。3.49 的 palette 有 20 色（7 個基本色＋13 個系統色），
// 以前上限是 16，第 16 號以後的色會全部變成黑（cmap 初始值 0）。
constexpr int kMaxPalette = 32;
static_assert((kMaxPalette & (kMaxPalette - 1)) == 0, "kMaxPalette must be a power of two");

esp_lcd_panel_handle_t g_panel = nullptr;
uint16_t *g_strip[kStripBuffers] = {};  // 內部 DMA RAM，每塊 kStripBytes
SemaphoreHandle_t g_free = nullptr;                     // 計數號誌：還沒被 DMA 佔住的條緩衝數（目前一塊）
bool g_on = false;
uint32_t g_last_active = 0;
uint32_t g_off_at = 0;  // display_off 發生的時間（毫秒）；亮著時沒意義
uint32_t g_idle_ms = kIdleTimeoutMs;  // 閒置關屏的毫秒數；0＝不自動關
bool g_state_pending = false;         // 亮滅的變化還沒被 display_state_poll 取走（只留最新的一則）
bool g_state_on = false;
ScreenWhy g_state_why = ScreenWhy::Boot;
// present 成功次數（累計）與上一次印 log 的時間。前 5 幀每幀印，之後每 60 秒最多印一行。
constexpr uint32_t kPresentLogFirst = 5;
constexpr int64_t kPresentLogEveryUs = 60LL * 1000 * 1000;
uint32_t g_present_ok = 0;
int64_t g_present_logged_us = 0;

// SPI 傳完一條（ISR 內）：還一塊緩衝。每條都是單一 chunk，所以每條剛好回呼一次。
bool IRAM_ATTR on_strip_done(esp_lcd_panel_io_handle_t, esp_lcd_panel_io_event_data_t *, void *) {
  BaseType_t woken = pdFALSE;
  xSemaphoreGiveFromISR(g_free, &woken);
  return woken == pdTRUE;
}

// 面板的初始化：只要「離開睡眠」和「開顯示」。不能用驅動內建的預設序列——那一份是別款面板的整套暫存器設定，
// 結尾還是 0x22（ALL PIXELS OFF，所有像素強制全黑，之後沒有人解除），面板收到再多像素也是黑的
// （2026-11-19 owner 回報實體面板什麼都沒顯示；顯示讀回只讀了 framebuffer，面板從來沒驗過）。
// V2 官方 11_FactoryProgram/main/main.cpp 的 lcd_init_cmds 就是這兩條，延遲各 100 ms（owner 的實測韌體同）。
const uint8_t kNoParam[] = {0x00};
const axs15231b_lcd_init_cmd_t kInitCmds[] = {
    {0x11, kNoParam, 0, 100},  // SLPOUT
    {0x29, kNoParam, 0, 100},  // DISPON
};

// 具名色 → RGB565（和 boards/*.toml 的 [colors] 對齊）。QSPI 面板要高位元組在前（big-endian），ESP32 是 little-endian，
// 所以存進去的值先交換位元組（V2 官方 lv_conf 的 LV_COLOR_16_SWAP 同義；owner 的移植在 flush 裡用 lv_draw_sw_rgb565_swap；沒交換的話黑白看起來對、其他顏色全錯）。
uint16_t rgb565(uint8_t r, uint8_t g, uint8_t b) {
  uint16_t v = static_cast<uint16_t>(((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3));
  return static_cast<uint16_t>((v << 8) | (v >> 8));
}

// 名字要和契約 [colors] 的色碼逐一對齊（tests/test_v2_bringup.py 的 SystemColors 會核對板子 palette 裡的每個色名）。
// 沒列在這裡的名字會被畫成白色：palette 加新色就要同時加在這張表。
uint16_t color_of(const char *name) {
  if (!strcmp(name, "black")) return rgb565(0x00, 0x00, 0x00);
  if (!strcmp(name, "red")) return rgb565(0xD0, 0x00, 0x00);
  if (!strcmp(name, "yellow")) return rgb565(0xF0, 0xD0, 0x00);
  if (!strcmp(name, "green")) return rgb565(0x00, 0xA0, 0x00);
  if (!strcmp(name, "blue")) return rgb565(0x00, 0x50, 0xE0);
  if (!strcmp(name, "gray")) return rgb565(0x80, 0x80, 0x80);
  // 系統色（touch bar v2）
  if (!strcmp(name, "key")) return rgb565(0x2A, 0x2A, 0x2C);
  if (!strcmp(name, "nav")) return rgb565(0x3A, 0x3A, 0x3C);
  if (!strcmp(name, "sub")) return rgb565(0x9A, 0x9A, 0x9A);
  if (!strcmp(name, "run_bg")) return rgb565(0x0B, 0x23, 0x50);
  if (!strcmp(name, "run_fg")) return rgb565(0x7F, 0xB0, 0xFF);
  if (!strcmp(name, "ok_bg")) return rgb565(0x0B, 0x33, 0x12);
  if (!strcmp(name, "ok_fg")) return rgb565(0x5E, 0xE0, 0x7A);
  if (!strcmp(name, "warn_bg")) return rgb565(0x3A, 0x30, 0x00);
  if (!strcmp(name, "warn_fg")) return rgb565(0xFF, 0xE1, 0x4D);
  if (!strcmp(name, "err_bg")) return rgb565(0x3D, 0x08, 0x08);
  if (!strcmp(name, "err_fg")) return rgb565(0xFF, 0x6B, 0x6B);
  if (!strcmp(name, "danger_bg")) return rgb565(0x2A, 0x06, 0x06);
  if (!strcmp(name, "danger_fg")) return rgb565(0xFF, 0x4D, 0x4D);
  return rgb565(0xFF, 0xFF, 0xFF);  // white（預設）
}

// 建 panel io＋面板物件（不送任何指令、不重置）。重置要在這之後、esp_lcd_panel_init 之前（見 reset_panel）。
bool make_panel(esp_lcd_panel_io_color_trans_done_cb_t on_done, esp_lcd_panel_handle_t *panel) {
  esp_lcd_panel_io_handle_t io = nullptr;
  esp_lcd_panel_io_spi_config_t io_cfg = AXS15231B_PANEL_IO_QSPI_CONFIG(kCs, on_done, nullptr);
  io_cfg.pclk_hz = kPclkHz;
  if (esp_lcd_new_panel_io_spi((esp_lcd_spi_bus_handle_t)SPI3_HOST, &io_cfg, &io) != ESP_OK) {
    ESP_LOGE(kTag, "panel io failed");
    return false;
  }
  axs15231b_vendor_config_t vendor = {};
  vendor.flags.use_qspi_interface = 1;  // 沒有它驅動悄悄走 SPI：init 指令照樣 log success，像素一個都不會上屏
  vendor.init_cmds = kInitCmds;
  vendor.init_cmds_size = sizeof(kInitCmds) / sizeof(kInitCmds[0]);
  esp_lcd_panel_dev_config_t panel_cfg = {};
  panel_cfg.reset_gpio_num = GPIO_NUM_NC;  // 重置腳在擴充器上，驅動自己的重置是軟體 SWRESET，不用（見 reset_panel）
  panel_cfg.rgb_ele_order = LCD_RGB_ELEMENT_ORDER_RGB;
  panel_cfg.bits_per_pixel = 16;
  panel_cfg.vendor_config = &vendor;
  if (esp_lcd_new_panel_axs15231b(io, &panel_cfg, panel) != ESP_OK) {
    ESP_LOGE(kTag, "panel install failed");
    return false;
  }
  return true;
}

// 面板重置：TCA9554 EXIO5（LCD_RST），V2 官方 main.cpp 的 example_lcd_reset 時序：高 30 ms → 低 250 ms → 高 30 ms。
// 不呼叫 esp_lcd_panel_reset（reset_gpio_num 是 NC，它會改送 SWRESET 0x01，官方也不用）。
constexpr uint32_t kRstHighBeforeMs = 30;
constexpr uint32_t kRstLowMs = 250;
constexpr uint32_t kRstHighAfterMs = 30;

bool reset_panel() {
  bool ok = expander_set(kExioLcdRst, true);
  vTaskDelay(pdMS_TO_TICKS(kRstHighBeforeMs));
  ok = expander_set(kExioLcdRst, false) && ok;
  vTaskDelay(pdMS_TO_TICKS(kRstLowMs));
  ok = expander_set(kExioLcdRst, true) && ok;
  vTaskDelay(pdMS_TO_TICKS(kRstHighAfterMs));
  return ok;
}

}  // namespace

// 整幀分條送：每條 64 行全寬、y 從 0 由上而下，一塊緩衝；fill 把這一條（從面板第 r0 行起）填進緩衝。
// 清黑與開機測試圖共用，走和 display_present_indexed 同一條送法（RAMWR 起頭、之後 RAMWRC 接續）。失敗只記 log，回傳 false。
static bool wait_idle();
static bool draw_strips(const char *what, void (*fill)(uint16_t *out, int r0)) {
  for (int r0 = 0; r0 < kPanelH; r0 += kStripRows) {
    if (xSemaphoreTake(g_free, pdMS_TO_TICKS(1000)) != pdTRUE) {
      ESP_LOGW(kTag, "%s: strip buffer never came back (row %d)", what, r0);
      return false;
    }
    fill(g_strip[0], r0);
    esp_err_t e = esp_lcd_panel_draw_bitmap(g_panel, 0, r0, kPanelW, r0 + kStripRows, g_strip[0]);
    if (e != ESP_OK) {
      ESP_LOGW(kTag, "%s: draw strip at row %d failed: %s", what, r0, esp_err_to_name(e));
      xSemaphoreGive(g_free);
      return false;
    }
  }
  if (!wait_idle()) {
    ESP_LOGW(kTag, "%s: frame did not finish within 1 s", what);
    return false;
  }
  return true;
}

// 把整個面板清成黑再開背光：重置後面板記憶體的內容沒有保證，背光先亮就會看到雜訊，直到第一幀送到
// （節點開機到第一幀可能要好幾秒）。官方也是等第一幀畫好才開背光（main.cpp：lv_timer_handler 後才 example_lcd_backlight_set）。
// 0x0000 位元組交換前後都是黑。
static void fill_black(uint16_t *out, int) { memset(out, 0, kStripBytes); }
static void clear_to_black() { draw_strips("clear", fill_black); }

// 開機測試圖：沿面板長邊（640 行）分四段，各 160 行，由上而下紅／綠／藍／白。顏色用純色，位元組交換和 present 一樣。
// 160 不是 64 的倍數，所以一條裡可能跨兩種顏色，逐行決定。
constexpr int kBandRows = kPanelH / 4;
static void fill_test_pattern(uint16_t *out, int r0) {
  const uint16_t bands[4] = {rgb565(0xFF, 0x00, 0x00), rgb565(0x00, 0xFF, 0x00), rgb565(0x00, 0x00, 0xFF), rgb565(0xFF, 0xFF, 0xFF)};
  for (int r = 0; r < kStripRows; ++r) {
    const uint16_t c = bands[(r0 + r) / kBandRows];
    for (int x = 0; x < kPanelW; ++x) out[r * kPanelW + x] = c;
  }
}
constexpr uint32_t kTestPatternHoldMs = 3000;

static void note_state(bool on, ScreenWhy why) {
  g_state_pending = true;
  g_state_on = on;
  g_state_why = why;
}

bool display_init(bool lit, ScreenWhy why, bool test_pattern) {
  backlight_init();  // 最開頭：GPIO42 輸出＋下拉、拉低（最亮），緊接著交給 LEDC（V2 官方 example_lcd_pwm_off_early → lcd_bl_pwm_bsp_init）
  if (!expander_ready()) {
    ESP_LOGE(kTag, "tca9554 is not up: no panel reset and no backlight, display disabled");
    return false;
  }
  // 觸控診斷：只讀、幾毫秒，在觸控匯流排上探測 0x3B（owner 的實測韌體上觸控也 I2C 失敗，這次不處理觸控）。
  i2c_probe_touch("boot", 0);  // 還沒碰面板重置：晶片從上電以來的狀態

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
  bool strips_ok = g_free != nullptr;
  for (auto *b : g_strip) {
    strips_ok = strips_ok && b != nullptr;
  }
  if (!strips_ok) {
    ESP_LOGE(kTag, "no DMA RAM for the strip buffers");
    return false;
  }
  if (!make_panel(on_strip_done, &g_panel)) {
    return false;
  }
  // 面板物件建好之後、esp_lcd_panel_init 之前重置（官方順序）。
  if (!reset_panel()) {
    ESP_LOGE(kTag, "panel reset through EXIO%d failed", kExioLcdRst);
    return false;
  }
  ESP_LOGI(kTag, "panel reset through EXIO%d (high %u, low %u, high %u ms)", kExioLcdRst,
           static_cast<unsigned>(kRstHighBeforeMs), static_cast<unsigned>(kRstLowMs), static_cast<unsigned>(kRstHighAfterMs));
  if (esp_lcd_panel_init(g_panel) != ESP_OK) {
    ESP_LOGE(kTag, "panel init failed");
    return false;
  }
  i2c_probe_touch("after-panel-init", 0);
  clear_to_black();
  if (!lit) {
    esp_lcd_panel_disp_on_off(g_panel, false);  // 電池上的定時喚醒：面板起來但不亮，和 display_off 之後的狀態一樣（BL_EN 還是開機時的關）
    g_off_at = static_cast<uint32_t>(esp_timer_get_time() / 1000);
    note_state(false, why);
    ESP_LOGI(kTag, "panel up, %dx%d, dark (backlight stays off)", kPanelW, kPanelH);
    return true;
  }
  display_on(why);  // 先 DISPON 再開背光（BL_EN）：面板完全起來之後才亮
  ESP_LOGI(kTag, "panel up, %dx%d, backlight BL_EN on", kPanelW, kPanelH);
  if (test_pattern && draw_strips("test pattern", fill_test_pattern)) {
    ESP_LOGI(kTag, "boot test pattern shown (R/G/B/W bands)");
    vTaskDelay(pdMS_TO_TICKS(kTestPatternHoldMs));  // 停 3 秒：肉眼看得到；之後第一次 present 會蓋掉它
  }
  return true;
}

void display_on(ScreenWhy why) {
  if (g_panel != nullptr && !g_on) {
    esp_lcd_panel_disp_on_off(g_panel, true);  // 先 DISPON 再開背光：不要亮出一片沒內容的面板
    backlight_on();
    g_on = true;
    note_state(true, why);
  }
  display_mark_activity();
}

void display_off(ScreenWhy why) {
  if (g_panel != nullptr && g_on) {
    backlight_off();                             // 先關背光（BL_EN；DISPOFF 管不到背光電源），再 DISPOFF
    esp_lcd_panel_disp_on_off(g_panel, false);   // 面板本身一個 SPI 指令；不碰電源、時脈、PM，和 USB 無關
    g_on = false;
    g_off_at = static_cast<uint32_t>(esp_timer_get_time() / 1000);
    note_state(false, why);
  }
}

bool display_is_on() { return g_on; }

int32_t display_off_age_ms(uint32_t now_ms) { return g_on ? -1 : static_cast<int32_t>(now_ms - g_off_at); }

void display_mark_activity() { g_last_active = static_cast<uint32_t>(esp_timer_get_time() / 1000); }

void display_set_idle(uint32_t seconds) {
  g_idle_ms = seconds * 1000u;
  ESP_LOGI(kTag, "idle screen-off after %u s%s", static_cast<unsigned>(seconds), seconds == 0 ? " (never)" : "");
}

bool display_state_poll(bool *on, ScreenWhy *why) {
  if (!g_state_pending || on == nullptr || why == nullptr) {
    return false;
  }
  g_state_pending = false;
  *on = g_state_on;
  *why = g_state_why;
  return true;
}

void display_idle_check(uint32_t now_ms) {
  if (g_on && g_idle_ms != 0 && now_ms - g_last_active >= g_idle_ms) {
    ESP_LOGI(kTag, "idle %u ms, display off", static_cast<unsigned>(now_ms - g_last_active));
    display_off(ScreenWhy::Idle);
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
// 現在：每條 64 行（22 KB，和官方 flush 同）轉進內部 DMA RAM、排進佇列，一塊緩衝；上一條送完（完成回呼還緩衝）才轉下一條，函式回來前等全部送完。
// 失敗時把錯誤碼印出來（下次真機看這一行就知道真正的原因）。
bool display_present_indexed(const uint8_t *fb, int w, int h, const char *const *palette, int palette_count) {
  if (g_panel == nullptr || g_strip[0] == nullptr || fb == nullptr) {
    return false;
  }
  if (w != kSceneW || h != kSceneH) {
    return false;
  }
  uint16_t cmap[kMaxPalette] = {};
  for (int i = 0; i < palette_count && i < kMaxPalette; ++i) {
    cmap[i] = color_of(palette[i]);
  }
  const int64_t t0_us = esp_timer_get_time();
  // 關著的螢幕不會被新畫面點亮（SLEEP SCREEN、閒置關屏之後 app 照常送畫面，面板記憶體照樣更新）；要亮只有碰一下、按 BOOT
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
        out[r * kPanelW + c] = cmap[fb[sy * kSceneW + sx] & (kMaxPalette - 1)];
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
  if (ok) {
    const int64_t now_us = esp_timer_get_time();
    ++g_present_ok;
    if (g_present_ok <= kPresentLogFirst || now_us - g_present_logged_us >= kPresentLogEveryUs) {
      g_present_logged_us = now_us;
      ESP_LOGI(kTag, "present #%u ok (%u ms)", static_cast<unsigned>(g_present_ok), static_cast<unsigned>((now_us - t0_us) / 1000));
    }
  }
  return ok;
}

}  // namespace board
