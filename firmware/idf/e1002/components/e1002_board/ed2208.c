// 見 ed2208.h 與 SOURCE.md。
#include "ed2208.h"

#include <string.h>

#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "e1002_pins.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char *TAG = "ed2208";

#define SPI_HOST SPI2_HOST
#define SPI_HZ (4 * 1000 * 1000) /* Zephyr dts：mipi-max-frequency 4 MHz。Seeed_GFX 用 10 MHz；192 KB 在 4 MHz 約 0.4 秒，比起刷新的 15 秒可以忽略 */
#define CHUNK 4000               /* 內部 DMA 緩衝（從 PSRAM 一次丟整張給 SPI 的做法在 3.49 上失敗過，所以分塊） */
#define BUSY_POLL_MS 10          /* Seeed_GFX CHECK_BUSY：delay(10) 之後讀、為高就離開 */
#define BUSY_TIMEOUT_MS 5000     /* Zephyr ED2208_GCA_BUSY_TIMEOUT_MS：一般操作 */
#define REFRESH_TIMEOUT_MS 40000 /* Zephyr ED2208_GCA_REFRESH_TIMEOUTMS：刷新 */
#define RESET_LOW_MS 20          /* Seeed_GFX ED2208_Init.h：RST 低 20 ms、高 10 ms */
#define RESET_HIGH_MS 10

#define CMD_PON 0x04
#define CMD_DSLP 0x07
#define CMD_DTM 0x10
#define CMD_DRF 0x12
#define CMD_POF 0x02
#define CMD_WINDOW 0x83     /* 局部視窗（GxEPD2 _setPartialRamArea）：後面接 e1002_window_params 的 9 個 byte */
#define CMD_CDI 0x50        /* 初始化序列裡是 0x3F；局部刷新在 DRF 之前改成 0xFF（GxEPD2 refresh(x,y,w,h)：border floating） */
#define CDI_PARTIAL 0xFF
#define DSLP_CHECK 0xA5

// {命令, 參數個數, 參數...}：ED2208_Init.h 的 writecommand／writedata 逐條照抄（TRES 的寬高是 800×480）。
// 不含 reset 與最後的 PON（0x04）。
const uint8_t ED2208_INIT_SEQ[] = {
    0xAA, 6, 0x49, 0x55, 0x20, 0x08, 0x09, 0x18, /* CMDH */
    0x01, 6, 0x3F, 0x00, 0x32, 0x2A, 0x0E, 0x2A, /* PWRR */
    0x00, 2, 0x5F, 0x69,                         /* PSR */
    0x03, 4, 0x00, 0x54, 0x00, 0x44,             /* POFS */
    0x05, 4, 0x40, 0x1F, 0x1F, 0x2C,             /* BTST1 */
    0x06, 4, 0x6F, 0x1F, 0x16, 0x25,             /* BTST2 */
    0x08, 4, 0x6F, 0x1F, 0x1F, 0x22,             /* BTST3 */
    0x13, 2, 0x00, 0x04,                         /* IPC */
    0x30, 1, 0x02,                               /* PLL */
    0x41, 1, 0x00,                               /* TSE */
    0x50, 1, 0x3F,                               /* CDI */
    0x60, 2, 0x02, 0x00,                         /* TCON */
    0x61, 4, 0x03, 0x20, 0x01, 0xE0,             /* TRES：800（0x0320）× 480（0x01E0） */
    0x82, 1, 0x1E,                               /* VDCS */
    0x84, 1, 0x01,                               /* T_VDCS */
    0x86, 1, 0x00,                               /* AGID */
    0xE3, 1, 0x2F,                               /* PWS */
    0xE0, 1, 0x00,                               /* CCSET */
    0xE6, 1, 0x00,                               /* TSSET */
};
const size_t ED2208_INIT_SEQ_LEN = sizeof(ED2208_INIT_SEQ);

static spi_device_handle_t g_spi;
static uint8_t *g_dma; /* CHUNK bytes，內部 DMA 記憶體 */
static int g_ready;

static void cs(int level) { gpio_set_level(E1002_PIN_EPD_CS, level); }

static int spi_bytes(const uint8_t *p, size_t n)
{
    spi_transaction_t t;

    memset(&t, 0, sizeof(t));
    t.length = 8u * n;
    t.tx_buffer = p;
    return spi_device_polling_transmit(g_spi, &t) == ESP_OK ? 0 : -1;
}

// 命令：DC 低、CS 低、一個 byte、CS 高（Seeed_GFX writecommand）。
static int cmd(uint8_t c)
{
    int rc;

    gpio_set_level(E1002_PIN_EPD_DC, 0);
    cs(0);
    rc = spi_bytes(&c, 1);
    cs(1);
    return rc;
}

// 參數：DC 高；每個 byte 各自一次 CS（Seeed_GFX writedata）。
static int data1(uint8_t d)
{
    int rc;

    gpio_set_level(E1002_PIN_EPD_DC, 1);
    cs(0);
    rc = spi_bytes(&d, 1);
    cs(1);
    return rc;
}

static void (*g_idle_hook)(void);

void ed2208_set_idle_hook(void (*hook)(void))
{
    g_idle_hook = hook;
}

// 等 BUSY# 變高（高＝閒）。回傳等了幾毫秒；逾時時 *timed_out 設 1。
// 一次整頁刷新要等約 20 秒：這段時間主迴圈（核心）整個被阻塞在這裡，沒有人在輪詢按鍵。每個輪詢週期（BUSY_POLL_MS）呼叫一次 idle hook，
// 讓板子層在等的時候繼續取樣按鍵、事件排隊，刷新結束後核心才補送（ed2208_set_idle_hook）。
static uint32_t wait_idle(uint32_t timeout_ms, int *timed_out)
{
    int64_t t0 = esp_timer_get_time();
    uint32_t ms;

    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(BUSY_POLL_MS));
        if (g_idle_hook != NULL) {
            g_idle_hook();
        }
        ms = (uint32_t)((esp_timer_get_time() - t0) / 1000);
        if (gpio_get_level(E1002_PIN_EPD_BUSY)) {
            return ms;
        }
        if (ms >= timeout_ms) {
            *timed_out = 1;
            ESP_LOGE(TAG, "BUSY did not go high within %u ms", (unsigned)timeout_ms);
            return ms;
        }
    }
}

static int hw_init(void)
{
    gpio_config_t out = {};
    gpio_config_t in = {};

    if (g_ready) {
        return 0;
    }
    out.mode = GPIO_MODE_OUTPUT;
    out.pin_bit_mask = (1ULL << E1002_PIN_EPD_CS) | (1ULL << E1002_PIN_EPD_DC) | (1ULL << E1002_PIN_EPD_RST);
    if (gpio_config(&out) != ESP_OK) {
        return -1;
    }
    cs(1);
    gpio_set_level(E1002_PIN_EPD_RST, 1);
    in.mode = GPIO_MODE_INPUT;
    in.pin_bit_mask = 1ULL << E1002_PIN_EPD_BUSY;
    in.pull_up_en = GPIO_PULLUP_ENABLE; /* Zephyr dts：busy-gpios 帶 GPIO_PULL_UP */
    if (gpio_config(&in) != ESP_OK) {
        return -1;
    }
    {
        spi_bus_config_t bus = {};
        spi_device_interface_config_t dev = {};

        bus.mosi_io_num = E1002_PIN_MOSI;
        bus.miso_io_num = -1; /* 面板是單向；MISO（GPIO8）留給 SD 卡 */
        bus.sclk_io_num = E1002_PIN_SCK;
        bus.quadwp_io_num = -1;
        bus.quadhd_io_num = -1;
        bus.max_transfer_sz = CHUNK;
        dev.clock_speed_hz = SPI_HZ;
        dev.mode = 0;
        dev.spics_io_num = -1; /* CS 自己控制：命令一個 byte 一次，畫面資料整串一次 */
        dev.queue_size = 1;
        if (spi_bus_initialize(SPI_HOST, &bus, SPI_DMA_CH_AUTO) != ESP_OK ||
            spi_bus_add_device(SPI_HOST, &dev, &g_spi) != ESP_OK) {
            return -1;
        }
    }
    g_dma = (uint8_t *)heap_caps_malloc(CHUNK, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    if (g_dma == NULL) {
        return -1;
    }
    g_ready = 1;
    return 0;
}

static int refresh_impl(ed2208_fill_fn fill, void *ctx, const e1002_rect *win, ed2208_stats *st);

int ed2208_refresh(ed2208_fill_fn fill, void *ctx, ed2208_stats *st) { return refresh_impl(fill, ctx, NULL, st); }

int ed2208_refresh_window(ed2208_fill_fn fill, void *ctx, const e1002_rect *win, ed2208_stats *st)
{
    return win == NULL ? -1 : refresh_impl(fill, ctx, win, st);
}

// 0x83 ＋ 9 個參數；和初始化序列一樣，每個 byte 各自一次 CS（GxEPD2 的 _writeData 同）。
static int set_window(const uint8_t wp[E1002_WINDOW_PARAM_BYTES])
{
    int rc = cmd(CMD_WINDOW);
    unsigned k;

    for (k = 0; k < E1002_WINDOW_PARAM_BYTES && rc == 0; ++k) {
        rc = data1(wp[k]);
    }
    return rc;
}

// 一次刷新。win 為 NULL＝整頁（和以前一模一樣）；不為 NULL＝局部：只多了 0x83 視窗（DTM 前、DRF 前各一次）和 DRF 前的 CDI 0xFF。
static int refresh_impl(ed2208_fill_fn fill, void *ctx, const e1002_rect *win, ed2208_stats *st)
{
    uint8_t wp[E1002_WINDOW_PARAM_BYTES];
    size_t total = ED2208_PACKED_BYTES;
    ed2208_stats s;
    size_t i, off = 0;
    int rc = 0;

    memset(&s, 0, sizeof(s));
    if (win != NULL) {
        e1002_window_params(win, wp);
        total = (size_t)(win->w / 2) * (size_t)win->h;
    }
    if (hw_init() != 0) {
        return -1;
    }
    // 重置：RST 低 20 ms → 高 10 ms
    gpio_set_level(E1002_PIN_EPD_RST, 0);
    vTaskDelay(pdMS_TO_TICKS(RESET_LOW_MS));
    gpio_set_level(E1002_PIN_EPD_RST, 1);
    vTaskDelay(pdMS_TO_TICKS(RESET_HIGH_MS));
    // 初始化序列
    for (i = 0; i < ED2208_INIT_SEQ_LEN && rc == 0;) {
        uint8_t c = ED2208_INIT_SEQ[i], n = ED2208_INIT_SEQ[i + 1], k;

        rc = cmd(c);
        for (k = 0; k < n && rc == 0; ++k) {
            rc = data1(ED2208_INIT_SEQ[i + 2 + k]);
        }
        i += 2u + n;
    }
    if (rc == 0) {
        rc = cmd(CMD_PON); /* PON，等 BUSY */
        s.pon_ms = wait_idle(BUSY_TIMEOUT_MS, &s.timed_out);
    }
    // DTM：10 之後接 4 bit 色碼的整張畫面（局部：視窗內的畫面，先送 0x83），CS 整串拉著（Zephyr 的 frame_incomplete；Waveshare 的驅動也是）
    if (rc == 0 && win != NULL) {
        rc = set_window(wp);
    }
    if (rc == 0) {
        rc = cmd(CMD_DTM);
    }
    if (rc == 0) {
        gpio_set_level(E1002_PIN_EPD_DC, 1);
        cs(0);
        while (rc == 0 && off < total) {
            size_t n = fill(ctx, off, g_dma, CHUNK);

            if (n == 0) {
                break;
            }
            rc = spi_bytes(g_dma, n);
            off += n;
        }
        cs(1);
        if (rc == 0 && off != total) {
            ESP_LOGE(TAG, "picture data was %u bytes, the panel wants %u", (unsigned)off, (unsigned)total);
            rc = -1;
        }
    }
    // 局部：DRF 之前再送一次視窗、CDI 改 0xFF（GxEPD2 refresh(x,y,w,h) 的順序：視窗 → 0x50 0xFF → 0x12 00）
    if (rc == 0 && win != NULL) {
        rc = set_window(wp) || cmd(CMD_CDI) || data1(CDI_PARTIAL);
    }
    // DRF：12 00，等 BUSY（約 15–20 秒）；POF：02 00，等 BUSY；DSLP：07 A5
    if (rc == 0) {
        rc = cmd(CMD_DRF) || data1(0x00);
        vTaskDelay(pdMS_TO_TICKS(1));
        s.drf_ms = wait_idle(REFRESH_TIMEOUT_MS, &s.timed_out);
    }
    if (rc == 0) {
        rc = cmd(CMD_POF) || data1(0x00);
        vTaskDelay(pdMS_TO_TICKS(1));
        s.pof_ms = wait_idle(BUSY_TIMEOUT_MS, &s.timed_out);
    }
    if (rc == 0) {
        rc = cmd(CMD_DSLP) || data1(DSLP_CHECK);
    }
    s.busy_ms = s.pon_ms + s.drf_ms + s.pof_ms;
    if (st != NULL) {
        *st = s;
    }
    return rc;
}
