// SSD1677 電子紙驅動（GDEM0397T81，800×480，單色）。沿用原廠 esp_lcd_panel_ssd1677.c 的流程（命令、參數、延遲、LUT、全刷／局刷順序），
// 去掉它的 esp_lcd_panel 外殼與 LVGL 相關的部分，加上 BUSY 等待上限、失敗不當機。每一處和原廠不同的地方見 SOURCE.md。
#ifndef SSD1677_H
#define SSD1677_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "driver/spi_master.h"
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    spi_host_device_t host;
    int mosi, sclk, cs, dc, rst, busy;
    uint32_t clk_hz;
} ssd1677_cfg_t;

typedef struct ssd1677 ssd1677_t;

// 建 SPI 匯流排與面板 IO、配 DMA 緩衝（內部 RAM，48,000 bytes）。任何一步失敗回錯誤碼、不 abort，已建好的會釋放。
esp_err_t ssd1677_new(const ssd1677_cfg_t *cfg, ssd1677_t **out);

// 硬體重置、初始化（原廠 metalio_epd.cc：reset → 100 ms → init → 100 ms）。失敗（BUSY 逾時、SPI 錯誤）回錯誤碼；下一次 present 會再試。
esp_err_t ssd1677_start(ssd1677_t *d);

// 面板的 1 bpp 緩衝（48,000 bytes，內部 DMA 記憶體；1＝白）。呼叫端把畫面寫進這裡再 present；present 回來之前不要動它。
uint8_t *ssd1677_frame(ssd1677_t *d);

// 整頁：0x26＝0x24＝frame、fast LUT、0x22＝0xC7、0x20、等 BUSY、0x3F 0x01（原廠 FullRefreshBothSame 與 epaper_panel_refresh_screen 的 FULL 路徑）。
esp_err_t ssd1677_present_full(ssd1677_t *d);

// 局部：邊框 0x80、整幀只寫 0x24、partial LUT（上一次不是局刷才重載）、0x22＝0xCF、0x20、等 BUSY（原廠 DrawPartialDirty；
// 原廠不等 BUSY 就返回，這裡等，因為 node_core 的 display_present 是阻塞的契約）。依賴面板的 0x26 還是上一幀（ping-pong，原廠同）。
esp_err_t ssd1677_present_partial(ssd1677_t *d);

// 最近一次刷新的 BUSY 等待時間（毫秒）與累計逾時次數。
uint32_t ssd1677_last_busy_ms(const ssd1677_t *d);
uint32_t ssd1677_timeouts(const ssd1677_t *d);

#ifdef __cplusplus
}
#endif

#endif
