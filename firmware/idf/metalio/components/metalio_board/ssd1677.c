// 部分程式改寫自 CloudZao/Metalio-E-INK4@d12f481（Copyright (c) 2026 CloudZao，MIT；授權全文見 LICENSE-CloudZao，來源與差異見 SOURCE.md）。
// SSD1677 驅動：沿用 CloudZao/Metalio-E-INK4@d12f481 main/boards/metalio-e-ink-4/display/esp_lcd_panel_ssd1677.c 與 metalio_epd.cc 的流程。
// 命令、參數、延遲、LUT 載入順序、RAM 視窗、全刷／局刷順序逐項照抄（序列表與視窗算法在 metalio_logic.c，主機上有測試）；
// 和原廠不同的地方（BUSY 逾時、局刷同步等待、沒有 esp_lcd_panel 外殼、沒有 4 灰階）一一寫在 SOURCE.md。
#include "ssd1677.h"

#include <string.h>

#include "driver/gpio.h"
#include "esp_check.h"
#include "esp_heap_caps.h"
#include "esp_lcd_panel_io.h"
#include "esp_log.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "epd_lut_fastupdate.h"
#include "epd_lut_partial.h"
#include "metalio_logic.h"

static const char *TAG = "ssd1677";

// BUSY 等待上限（毫秒）。原廠是無限迴圈；這些是 BUSY 卡住時不當機的上限（記 log、回 ESP_ERR_TIMEOUT）。
#define BUSY_TIMEOUT_RESET_MS 3000u
#define BUSY_TIMEOUT_LUT_MS 3000u
#define BUSY_TIMEOUT_FULL_MS 10000u
#define BUSY_TIMEOUT_PARTIAL_MS 5000u
#define BUSY_TIMEOUT_IDLE_MS 5000u

typedef enum { LUT_NONE = 0, LUT_FAST, LUT_PARTIAL } lut_t;

struct ssd1677 {
    spi_host_device_t host;
    esp_lcd_panel_io_handle_t io;
    int rst, busy;
    lut_t loaded;
    uint8_t *frame;
    uint32_t last_busy_ms;
    uint32_t timeouts;
};

static esp_err_t wait_busy(ssd1677_t *d, uint32_t timeout_ms, const char *what)
{
    const int64_t t0 = esp_timer_get_time();

    while (gpio_get_level(d->busy)) {
        if ((uint32_t)((esp_timer_get_time() - t0) / 1000) >= timeout_ms) {
            d->timeouts++;
            ESP_LOGE(TAG, "BUSY still high after %u ms (%s)", (unsigned)timeout_ms, what);
            return ESP_ERR_TIMEOUT;
        }
        vTaskDelay(pdMS_TO_TICKS(1));
    }
    esp_rom_delay_us(100);   // 原廠 panel_epaper_wait_busy：BUSY 變低之後再等 100 us
    d->last_busy_ms = (uint32_t)((esp_timer_get_time() - t0) / 1000);
    return ESP_OK;
}

static esp_err_t tx(ssd1677_t *d, uint8_t cmd, const uint8_t *p, size_t n)
{
    return esp_lcd_panel_io_tx_param(d->io, cmd, p, n);
}

// 原廠 epaper_set_ram_area：資料進入模式 XY_INC_Y_DEC、RAM X／Y 起訖、X／Y 位址計數器
static esp_err_t set_ram_area(ssd1677_t *d, unsigned x, unsigned y, unsigned w, unsigned h)
{
    uint8_t ramx[4], ramy[4], xc[2], yc[2];
    const uint8_t entry = ML_EPD_ENTRY_XINC_YDEC;

    ml_epd_ram_area(x, y, w, h, ramx, ramy, xc, yc);
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_ENTRY_MODE, &entry, 1), TAG, "DATA_ENTRY_MODE");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_RAMX, ramx, 4), TAG, "RAMX");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_RAMY, ramy, 4), TAG, "RAMY");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_XCOUNTER, xc, 2), TAG, "X counter");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_YCOUNTER, yc, 2), TAG, "Y counter");
    return ESP_OK;
}

// 原廠 epaper_panel_load_lut（Epaper_LUT_By_MCU）：VCOM → GATE → SOURCE → LUT 波形，最後等 BUSY
static esp_err_t load_lut(ssd1677_t *d, const uint8_t *lut)
{
    ml_epd_lut_regs r;

    ml_epd_lut_regs_of(lut, &r);
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_VCOM, &r.vcom, 1), TAG, "VCOM lut");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_GATE_VOLTAGE, &r.gate, 1), TAG, "GATE lut");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_SOURCE_VOLTAGE, r.source, 3), TAG, "SOURCE lut");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_LUT, lut, ML_EPD_LUT_WAVE_BYTES), TAG, "WRITE_LUT");
    return wait_busy(d, BUSY_TIMEOUT_LUT_MS, "lut");
}

static esp_err_t ensure_lut(ssd1677_t *d, lut_t want)
{
    if (d->loaded == want) {
        return ESP_OK;
    }
    d->loaded = LUT_NONE;   // 載入途中失敗就當作沒載入，下次重載
    ESP_RETURN_ON_ERROR(load_lut(d, want == LUT_FAST ? kEpdLutFastUpdate : kEpdLutPartial), TAG, "load lut");
    d->loaded = want;
    return ESP_OK;
}

// 原廠 WriteBothPlanes／panel_epaper_set_vram：設 RAM 視窗（整面板）再寫指定的平面（0x24 或 0x26）
static esp_err_t write_plane(ssd1677_t *d, uint8_t cmd)
{
    ESP_RETURN_ON_ERROR(wait_busy(d, BUSY_TIMEOUT_IDLE_MS, "before write"), TAG, "busy before write");
    ESP_RETURN_ON_ERROR(set_ram_area(d, 0, 0, ML_PANEL_W, ML_PANEL_H), TAG, "ram area");
    return esp_lcd_panel_io_tx_color(d->io, cmd, d->frame, ML_PANEL_BYTES);
}

esp_err_t ssd1677_new(const ssd1677_cfg_t *cfg, ssd1677_t **out)
{
    ssd1677_t *d;
    esp_err_t e;
    spi_bus_config_t bus = {
        .mosi_io_num = cfg->mosi,
        .miso_io_num = -1,
        .sclk_io_num = cfg->sclk,
        .quadwp_io_num = -1,
        .quadhd_io_num = -1,
        .max_transfer_sz = ML_PANEL_BYTES + 8,   // 原廠 metalio_epd.cc：SSD1677_PANEL_BUFFER_SIZE + 8
    };
    esp_lcd_panel_io_spi_config_t io_cfg = {
        .cs_gpio_num = cfg->cs,
        .dc_gpio_num = cfg->dc,
        .spi_mode = 0,
        .pclk_hz = cfg->clk_hz,
        .trans_queue_depth = 10,
        .lcd_cmd_bits = 8,
        .lcd_param_bits = 8,
    };
    gpio_config_t rst_cfg = {.pin_bit_mask = 1ULL << cfg->rst, .mode = GPIO_MODE_OUTPUT};
    // 空閒偏 BUSY＝0（ready）：原廠 esp_lcd_new_panel_ssd1677 的 BUSY 設定（中斷不用，我們輪詢）
    gpio_config_t busy_cfg = {.pin_bit_mask = 1ULL << cfg->busy, .mode = GPIO_MODE_INPUT, .pull_down_en = GPIO_PULLDOWN_ENABLE};

    *out = NULL;
    d = calloc(1, sizeof(*d));
    if (d == NULL) {
        return ESP_ERR_NO_MEM;
    }
    d->host = cfg->host;
    d->rst = cfg->rst;
    d->busy = cfg->busy;
    d->frame = heap_caps_malloc(ML_PANEL_BYTES, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);   // 原廠：內部 DMA 緩衝；PSRAM 直接 DMA 易丟資料（原廠註解）
    if (d->frame == NULL) {
        free(d);
        return ESP_ERR_NO_MEM;
    }
    e = spi_bus_initialize(cfg->host, &bus, SPI_DMA_CH_AUTO);
    if (e != ESP_OK) {
        ESP_LOGE(TAG, "spi_bus_initialize: %s", esp_err_to_name(e));
        goto fail_frame;
    }
    e = esp_lcd_new_panel_io_spi((esp_lcd_spi_bus_handle_t)cfg->host, &io_cfg, &d->io);
    if (e != ESP_OK) {
        ESP_LOGE(TAG, "panel io: %s", esp_err_to_name(e));
        goto fail_bus;
    }
    // RST 推挽、空閒拉高（原廠註解：開漏浮空無板上拉時 RST 會一直偏低，屏不起）
    e = gpio_config(&rst_cfg);
    if (e == ESP_OK) {
        e = gpio_set_level(cfg->rst, 1);   // 原廠 reset_active_high＝false：空閒＝高
    }
    if (e == ESP_OK) {
        e = gpio_config(&busy_cfg);
    }
    if (e != ESP_OK) {
        ESP_LOGE(TAG, "gpio: %s", esp_err_to_name(e));
        esp_lcd_panel_io_del(d->io);
        goto fail_bus;
    }
    *out = d;
    return ESP_OK;
fail_bus:
    spi_bus_free(cfg->host);
fail_frame:
    heap_caps_free(d->frame);
    free(d);
    return e;
}

// 原廠 epaper_panel_reset：RST 低 10 ms → 高 10 ms → 等 BUSY
static esp_err_t hw_reset(ssd1677_t *d)
{
    gpio_set_level(d->rst, 0);
    vTaskDelay(pdMS_TO_TICKS(10));
    gpio_set_level(d->rst, 1);
    vTaskDelay(pdMS_TO_TICKS(10));
    d->loaded = LUT_NONE;   // 重置後芯片的 LUT 失效
    return wait_busy(d, BUSY_TIMEOUT_RESET_MS, "reset");
}

// 原廠 epaper_panel_init：SWRST → 溫度感測 → ping-pong → booster → driver output → border → 載入快刷 LUT → RAM 視窗
static esp_err_t init_panel(ssd1677_t *d)
{
    ml_epd_step s;
    unsigned i;

    for (i = 0; ml_epd_init_step(i, &s) == 0; i++) {
        ESP_RETURN_ON_ERROR(tx(d, s.cmd, s.n != 0 ? s.params : NULL, s.n), TAG, "init step %u", i);
        if (s.delay_ms != 0) {
            vTaskDelay(pdMS_TO_TICKS(s.delay_ms));
        }
        if (i == 0) {
            d->loaded = LUT_NONE;
        }
    }
    ESP_RETURN_ON_ERROR(ensure_lut(d, LUT_FAST), TAG, "fast lut");
    return set_ram_area(d, 0, 0, ML_PANEL_W, ML_PANEL_H);
}

esp_err_t ssd1677_start(ssd1677_t *d)
{
    esp_err_t e = hw_reset(d);

    if (e != ESP_OK) {
        return e;   // BUSY 一直高：面板沒電或沒接；不往下送命令
    }
    vTaskDelay(pdMS_TO_TICKS(100));   // 原廠 metalio_epd.cc：reset 之後等 100 ms 再 init
    e = init_panel(d);
    if (e != ESP_OK) {
        return e;
    }
    vTaskDelay(pdMS_TO_TICKS(100));   // 原廠：init 之後再等 100 ms
    return ESP_OK;
}

uint8_t *ssd1677_frame(ssd1677_t *d) { return d->frame; }

esp_err_t ssd1677_present_full(ssd1677_t *d)
{
    const uint8_t post = ML_EPD_POST_FULL_PARAM;
    const uint8_t ctrl2 = ML_EPD_CTRL2_FULL;

    ESP_RETURN_ON_ERROR(write_plane(d, ML_EPD_CMD_WRITE_RED), TAG, "0x26");
    ESP_RETURN_ON_ERROR(write_plane(d, ML_EPD_CMD_WRITE_BW), TAG, "0x24");
    ESP_RETURN_ON_ERROR(ensure_lut(d, LUT_FAST), TAG, "fast lut");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_CTRL2, &ctrl2, 1), TAG, "CTRL2");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_ACTIVATE, NULL, 0), TAG, "ACTIVATE");
    ESP_RETURN_ON_ERROR(wait_busy(d, BUSY_TIMEOUT_FULL_MS, "full refresh"), TAG, "busy after full");
    return tx(d, ML_EPD_CMD_POST_FULL, &post, 1);   // 原廠：BUSY 完成後補 0x3F 0x01
}

esp_err_t ssd1677_present_partial(ssd1677_t *d)
{
    const uint8_t border = ML_EPD_BORDER_PARTIAL;
    const uint8_t ctrl2 = ML_EPD_CTRL2_PARTIAL;

    ESP_RETURN_ON_ERROR(wait_busy(d, BUSY_TIMEOUT_IDLE_MS, "before partial"), TAG, "busy before partial");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_BORDER, &border, 1), TAG, "BORDER partial");   // 原廠 epaper_panel_prepare_for_partial
    ESP_RETURN_ON_ERROR(write_plane(d, ML_EPD_CMD_WRITE_BW), TAG, "0x24");
    ESP_RETURN_ON_ERROR(ensure_lut(d, LUT_PARTIAL), TAG, "partial lut");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_CTRL2, &ctrl2, 1), TAG, "CTRL2");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_ACTIVATE, NULL, 0), TAG, "ACTIVATE");
    return wait_busy(d, BUSY_TIMEOUT_PARTIAL_MS, "partial refresh");
}

uint32_t ssd1677_last_busy_ms(const ssd1677_t *d) { return d->last_busy_ms; }
uint32_t ssd1677_timeouts(const ssd1677_t *d) { return d->timeouts; }
