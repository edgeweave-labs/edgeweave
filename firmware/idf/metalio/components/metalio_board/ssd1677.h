// SSD1677 電子紙驅動（GDEM0397T81，800×480，單色）。沿用原廠 esp_lcd_panel_ssd1677.c 的流程（命令、參數、延遲、LUT、全刷／局刷／快速全刷／待機／4 灰的順序），
// 去掉它的 esp_lcd_panel 外殼與 LVGL 相關的部分，加上 BUSY 等待上限、失敗不當機、局部視窗。每一處和原廠不同的地方見 SOURCE.md。
#ifndef SSD1677_H
#define SSD1677_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "driver/spi_master.h"
#include "esp_err.h"
#include "metalio_logic.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    spi_host_device_t host;
    int mosi, sclk, cs, dc, rst, busy;
    uint32_t clk_hz;
    // Optional: sleep (not poll) while the panel refreshes. Called with the time still left; returns 0 when it slept and woke (the wait looks at BUSY again), anything else when it did not sleep
    // (the wait then polls as usual). NULL = always poll. Only the wait that ends a refresh (the 0x20 ACTIVATE, about 0.5 to 1 s) uses it; short waits poll (SOURCE.md 53).
    int (*busy_sleep)(uint32_t max_ms);
} ssd1677_cfg_t;

typedef struct ssd1677 ssd1677_t;

// 建 SPI 匯流排與面板 IO、配 DMA 緩衝（內部 RAM：整面板 48,000 bytes 加局部視窗 25,600 bytes；視窗那塊配不到只記 log，局部刷新改成整面板寫入）。
// 任何一步失敗回錯誤碼、不 abort，已建好的會釋放。
esp_err_t ssd1677_new(const ssd1677_cfg_t *cfg, ssd1677_t **out);

// 硬體重置、初始化（原廠 metalio_epd.cc：reset → 100 ms → init → 100 ms）。失敗（BUSY 逾時、SPI 錯誤）回錯誤碼；下一次 present 會再試。
esp_err_t ssd1677_start(ssd1677_t *d);

// 選刷新路徑：false＝原廠預設（SSD1677_EPD_OPT_PATH＝0，0xC7／0xCF）；true＝優化檔（0xC4／0xCC，類比一直開著，要靠 ssd1677_power_down 關）。預設 false。
// 從 true 改回 false 時先把類比關掉。
esp_err_t ssd1677_set_opt_path(ssd1677_t *d, bool opt);
bool ssd1677_analog_on(const ssd1677_t *d);                // 優化檔刷完類比還開著＝true；呼叫端要在閒置一小段時間後呼叫 ssd1677_power_down
esp_err_t ssd1677_power_down(ssd1677_t *d);                // 0x22 0x83、0x20、等 BUSY（原廠 disp_on_off(false)）；類比本來就關著就什麼都不做

// 面板緩衝（48,000 bytes，內部 DMA 記憶體；1＝白；每列 100 bytes）：**面板上現在畫面的影子**。要更新畫面：
//   ssd1677_frame_begin → 改 *frame（整面板或只改 ml_rect 那一塊）→ ssd1677_present_*。
// frame_begin 先做完上一次局部刷新留下的收尾（把 RAM 的兩個平面都對齊成影子，局部刷新才不會留下半個畫面）；
// will_partial＝0（接下來是整頁刷新，整頁會把兩個平面整個重寫）就不做收尾。每次 present 前一定要呼叫，否則 present 回 ESP_ERR_INVALID_STATE。
esp_err_t ssd1677_frame_begin(ssd1677_t *d, int will_partial, uint8_t **frame);

// 整頁：mode 是 ML_RM_FULL（0xC7／0xC4）、ML_RM_FULL_FAST（0xD7，寫 0x1A 0x6A）、ML_RM_STANDBY（待機頁與關機畫面，和 FULL 同一個命令）。
// 0x26＝0x24＝frame、LUT、0x22、0x20、等 BUSY、（原廠預設路徑）0x3F 0x01（原廠 FullRefreshBothSame 與 epaper_panel_refresh_screen）。
esp_err_t ssd1677_present_full(ssd1677_t *d, int mode);

// 局部：邊框 0x80、只寫 0x24、partial LUT（上一次不是局刷才重載）、0x22＝0xCF／0xCC、0x20、等 BUSY（原廠 DrawPartialDirty；
// 原廠不等 BUSY 就返回，這裡等，因為 node_core 的 display_present 是阻塞的契約）。r 是 frame 裡改過的那一塊（NULL＝整面板）：
// 只把那一塊的 RAM 視窗（0x44／0x45／0x4E／0x4F）寫進 0x24。依賴「兩個 RAM 平面都等於刷新前的畫面」（frame_begin 的收尾保證）。
esp_err_t ssd1677_present_partial(ssd1677_t *d, const ml_rect *r);

// 4 灰（原廠 GrayOverlayAfterBwBase）：前提是面板上已經是 frame 的黑白底（剛 present 過）。lsb 寫 0x24、msb 寫 0x26（各 48,000 bytes，面板版面，任何記憶體），
// 灰 LUT、0x21 0x00、0x22 0xCC、0x20、等 BUSY，然後把兩個平面重寫成 frame（原廠 cleanup）。(lsb,msb)＝(0,1)淺灰、(1,1)深灰、(0,0)不動。
esp_err_t ssd1677_present_gray(ssd1677_t *d, const uint8_t *lsb, const uint8_t *msb);

// 最近一次刷新的 BUSY 等待時間（毫秒）、frame_begin 收尾花的時間，與累計逾時次數。
uint32_t ssd1677_last_busy_ms(const ssd1677_t *d);
uint32_t ssd1677_last_prep_ms(const ssd1677_t *d);
uint32_t ssd1677_timeouts(const ssd1677_t *d);

#ifdef __cplusplus
}
#endif

#endif
