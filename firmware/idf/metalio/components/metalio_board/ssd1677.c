// 部分程式改寫自 CloudZao/Metalio-E-INK4@d12f481（Copyright (c) 2026 CloudZao，MIT；授權全文見 LICENSE-CloudZao，來源與差異見 SOURCE.md）。
// SSD1677 驅動：沿用 CloudZao/Metalio-E-INK4@d12f481 main/boards/metalio-e-ink-4/display/esp_lcd_panel_ssd1677.c 與 metalio_epd.cc 的流程。
// 命令、參數、延遲、LUT 載入順序、RAM 視窗、全刷／快速全刷／局刷／待機／4 灰的順序逐項照抄（序列表、0x22 位元組、LUT 切換規則、視窗算法在 metalio_logic.c，主機上有測試）；
// 和原廠不同的地方（BUSY 逾時、局刷同步等待、局部視窗與 RAM 收尾、FULL_FAST 後的 LUT 記帳、沒有 esp_lcd_panel 外殼）一一寫在 SOURCE.md。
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

#include "epd_lut_4gray.h"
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
#define BUSY_TIMEOUT_GRAY_MS 10000u
#define BUSY_TIMEOUT_POWER_MS 3000u

// 局部視窗的暫存（內部 DMA RAM）：整面板的一半再多一點（核心的「過半就整頁」門檻是 50%，對齊 8 個像素之後會多一點點）。放不下的視窗改成整面板寫入。
#define REGION_BUF_BYTES 25600u

struct ssd1677 {
    spi_host_device_t host;
    esp_lcd_panel_io_handle_t io;
    int rst, busy;
    int (*busy_sleep)(uint32_t max_ms);
    int loaded;                // ML_LUT_*：晶片裡現在載著哪一份 LUT
    bool opt;                  // 優化檔（0xC4／0xCC）
    bool analog_on;            // 最近一次 0x22 之後類比還開著
    bool in_edit;              // frame_begin 之後、present 之前
    bool pend_valid;           // 上一次局部刷新之後，這一塊的兩個 RAM 平面還沒對齊成影子
    bool unsynced;             // 收尾被丟掉了（frame_begin 說接下來是整頁）：在整頁重寫兩個平面之前不准局刷
    ml_rect pend;
    uint8_t *frame;            // 影子：面板上現在的畫面（整面板，每列 100 bytes）
    uint8_t *rbuf;             // 局部視窗暫存（緊緻）；可能是 NULL
    uint32_t last_busy_ms;
    uint32_t last_prep_ms;
    uint32_t timeouts;
};

// sleepy: this is the wait that ends a refresh; with a busy_sleep hook the CPU sleeps through it (SOURCE.md 53), otherwise it polls as below.
static esp_err_t wait_busy_ex(ssd1677_t *d, uint32_t timeout_ms, const char *what, bool sleepy)
{
    const int64_t t0 = esp_timer_get_time();

    while (gpio_get_level(d->busy)) {
        const uint32_t elapsed = (uint32_t)((esp_timer_get_time() - t0) / 1000);
        if (elapsed >= timeout_ms) {
            d->timeouts++;
            ESP_LOGE(TAG, "BUSY still high after %u ms (%s)", (unsigned)timeout_ms, what);
            return ESP_ERR_TIMEOUT;
        }
        if (sleepy && d->busy_sleep != NULL && d->busy_sleep(timeout_ms - elapsed) == 0) {
            continue;                       // slept and woke: look at BUSY (the loop ends when it is low, the timeout above still bounds it)
        }
        // 偏差 50：前 100 ms 每 1 ms 看一次（短的命令、重置很快就回來），之後每 4 ms 看一次：一次刷新 560 到 1020 ms，
        // 不需要每毫秒喚醒一次（HZ 維持 1000，所以 vTaskDelay(1) 就是 1 ms）；最多多等 4 ms（不到刷新時間的 1％），喚醒次數少約七成
        vTaskDelay(pdMS_TO_TICKS((esp_timer_get_time() - t0) < 100000 ? 1u : 4u));
    }
    esp_rom_delay_us(100);   // 原廠 panel_epaper_wait_busy：BUSY 變低之後再等 100 us
    d->last_busy_ms = (uint32_t)((esp_timer_get_time() - t0) / 1000);
    return ESP_OK;
}

static esp_err_t wait_busy(ssd1677_t *d, uint32_t timeout_ms, const char *what)
{
    return wait_busy_ex(d, timeout_ms, what, false);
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

// tx_color 是排進佇列的非同步傳輸；任何一筆 tx_param 都會等前面的 color 傳輸做完（原廠註解）。
// 要改動（或釋放）剛送出去的緩衝之前，先送這筆無害的命令（資料進入模式，值本來就是這個）把它排空。
static esp_err_t spi_drain(ssd1677_t *d)
{
    const uint8_t entry = ML_EPD_ENTRY_XINC_YDEC;

    return tx(d, ML_EPD_CMD_ENTRY_MODE, &entry, 1);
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

static const uint8_t *lut_data(int id)
{
    switch (id) {
    case ML_LUT_FAST:
        return kEpdLutFastUpdate;
    case ML_LUT_PARTIAL:
        return kEpdLutPartial;
    case ML_LUT_GRAY:
        return kEpdLut4Gray;
    default:
        return NULL;
    }
}

static esp_err_t ensure_lut(ssd1677_t *d, int want)
{
    if (d->loaded == want) {
        return ESP_OK;
    }
    d->loaded = ML_LUT_NONE;   // 載入途中失敗就當作沒載入，下次重載
    ESP_RETURN_ON_ERROR(load_lut(d, lut_data(want)), TAG, "load lut");
    d->loaded = want;
    return ESP_OK;
}

// 原廠 WriteBothPlanes／panel_epaper_set_vram：先等面板閒、設 RAM 視窗再寫指定的平面（0x24 或 0x26）；r＝NULL 是整面板
static esp_err_t write_plane(ssd1677_t *d, uint8_t cmd, const ml_rect *r, const uint8_t *data, size_t n)
{
    ESP_RETURN_ON_ERROR(wait_busy(d, BUSY_TIMEOUT_IDLE_MS, "before write"), TAG, "busy before write");
    if (r == NULL) {
        ESP_RETURN_ON_ERROR(set_ram_area(d, 0, 0, ML_PANEL_W, ML_PANEL_H), TAG, "ram area");
    } else {
        ESP_RETURN_ON_ERROR(set_ram_area(d, (unsigned)r->x, (unsigned)r->y, (unsigned)r->w, (unsigned)r->h), TAG, "ram window");
    }
    return esp_lcd_panel_io_tx_color(d->io, cmd, data, n);
}

// 取 r 這一塊的資料：整面板直接用影子；視窗用緊緻暫存。視窗放不下（或沒配到暫存）回 NULL，呼叫端改整面板。
static const uint8_t *region_data(ssd1677_t *d, const ml_rect *r)
{
    if (r == NULL || ml_region_is_whole(r)) {
        return d->frame;
    }
    if (d->rbuf == NULL || ml_region_bytes(r) > REGION_BUF_BYTES) {
        return NULL;
    }
    ml_region_gather(d->frame, r, d->rbuf);
    return d->rbuf;
}

// 上一次局部刷新之後，把 pend 那一塊的兩個 RAM 平面都寫成影子（0x26 先、0x24 後，和原廠 WriteBothPlanes 同順序）。
// 為什麼要：局部刷新只寫 0x24，控制器的 ping-pong（0x37）刷新後會對調兩個平面，視窗以外的區域兩個平面不一樣（差一幀），
// 下一次視窗不同的局刷會把那些像素「更新」回上一幀。原廠每次整幀寫 0x24 所以不會碰到；視窗寫法要靠這一步保證兩個平面都等於面板上的畫面。
static esp_err_t flush_pending(ssd1677_t *d)
{
    const ml_rect r = d->pend;
    const uint8_t *src;
    const size_t n = ml_region_bytes(&r);

    if (!d->pend_valid) {
        return ESP_OK;
    }
    d->pend_valid = false;   // 失敗不重試：失敗＝面板不可信，上層會從硬體重置重來並整頁
    src = region_data(d, &r);
    if (src == NULL) {       // 不會發生（pend 只會是放得下的視窗或整面板），保險
        return ESP_ERR_INVALID_STATE;
    }
    ESP_RETURN_ON_ERROR(write_plane(d, ML_EPD_CMD_WRITE_RED, &r, src, n), TAG, "sync 0x26");
    ESP_RETURN_ON_ERROR(write_plane(d, ML_EPD_CMD_WRITE_BW, &r, src, n), TAG, "sync 0x24");
    return spi_drain(d);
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
    d->busy_sleep = cfg->busy_sleep;
    d->frame = heap_caps_malloc(ML_PANEL_BYTES, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);   // 原廠：內部 DMA 緩衝；PSRAM 直接 DMA 易丟資料（原廠註解）
    if (d->frame == NULL) {
        free(d);
        return ESP_ERR_NO_MEM;
    }
    d->rbuf = heap_caps_malloc(REGION_BUF_BYTES, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    if (d->rbuf == NULL) {
        ESP_LOGW(TAG, "no internal DMA memory for the partial window buffer (%u bytes): partial refresh writes the whole panel", (unsigned)REGION_BUF_BYTES);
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
    heap_caps_free(d->rbuf);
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
    d->loaded = ML_LUT_NONE;   // 重置後芯片的 LUT 失效
    d->analog_on = false;
    d->pend_valid = false;     // 重置後 RAM 不是我們的了；上層會整頁
    d->unsynced = false;
    d->in_edit = false;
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
            d->loaded = ML_LUT_NONE;
        }
    }
    ESP_RETURN_ON_ERROR(ensure_lut(d, ML_LUT_FAST), TAG, "fast lut");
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

bool ssd1677_analog_on(const ssd1677_t *d) { return d->analog_on; }

esp_err_t ssd1677_power_down(ssd1677_t *d)
{
    const uint8_t ctrl2 = ML_EPD_CTRL2_POWER_OFF;

    if (!d->analog_on) {
        return ESP_OK;
    }
    ESP_RETURN_ON_ERROR(wait_busy(d, BUSY_TIMEOUT_IDLE_MS, "before power off"), TAG, "busy before power off");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_CTRL2, &ctrl2, 1), TAG, "CTRL2 power off");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_ACTIVATE, NULL, 0), TAG, "ACTIVATE power off");
    ESP_RETURN_ON_ERROR(wait_busy(d, BUSY_TIMEOUT_POWER_MS, "power off"), TAG, "busy after power off");
    d->analog_on = false;
    return ESP_OK;
}

esp_err_t ssd1677_set_opt_path(ssd1677_t *d, bool opt)
{
    esp_err_t e = ESP_OK;

    if (d->opt && !opt) {
        e = ssd1677_power_down(d);
    }
    d->opt = opt;
    return e;
}

esp_err_t ssd1677_frame_begin(ssd1677_t *d, int will_partial, uint8_t **frame)
{
    const int64_t t0 = esp_timer_get_time();
    esp_err_t e = ESP_OK;

    d->last_prep_ms = 0;
    if (will_partial) {
        e = flush_pending(d);
    } else {
        d->unsynced = d->unsynced || d->pend_valid;   // 整頁會把兩個平面整個重寫，收尾可以丟；但丟了就不能在整頁之前局刷
        d->pend_valid = false;
    }
    d->last_prep_ms = (uint32_t)((esp_timer_get_time() - t0) / 1000);
    if (e != ESP_OK) {
        return e;
    }
    d->in_edit = true;
    *frame = d->frame;
    return ESP_OK;
}

// 原廠 epaper_panel_refresh_screen 的 0x22＋0x20＋等 BUSY（＋舊路徑的 0x3F）。LUT 與 FULL_FAST 的 0x1A 在呼叫端先處理。
static esp_err_t activate(ssd1677_t *d, int mode, uint32_t timeout_ms, const char *what)
{
    const uint8_t ctrl2 = ml_epd_ctrl2(mode, d->opt);
    const uint8_t post = ML_EPD_POST_FULL_PARAM;

    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_CTRL2, &ctrl2, 1), TAG, "CTRL2");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_ACTIVATE, NULL, 0), TAG, "ACTIVATE");
    ESP_RETURN_ON_ERROR(wait_busy_ex(d, timeout_ms, what, true), TAG, "busy after refresh");
    d->analog_on = ml_epd_analog_left_on(ctrl2);
    d->loaded = ml_epd_lut_after(mode);
    if (ml_epd_post_full(mode, d->opt)) {
        return tx(d, ML_EPD_CMD_POST_FULL, &post, 1);   // 原廠：BUSY 完成後補 0x3F 0x01（非優化路徑）
    }
    return ESP_OK;
}

esp_err_t ssd1677_present_full(ssd1677_t *d, int mode)
{
    if (mode != ML_RM_FULL && mode != ML_RM_FULL_FAST && mode != ML_RM_STANDBY) {
        return ESP_ERR_INVALID_ARG;
    }
    if (!d->in_edit) {
        return ESP_ERR_INVALID_STATE;
    }
    d->in_edit = false;
    d->pend_valid = false;
    ESP_RETURN_ON_ERROR(write_plane(d, ML_EPD_CMD_WRITE_RED, NULL, d->frame, ML_PANEL_BYTES), TAG, "0x26");
    ESP_RETURN_ON_ERROR(write_plane(d, ML_EPD_CMD_WRITE_BW, NULL, d->frame, ML_PANEL_BYTES), TAG, "0x24");
    d->unsynced = false;     // 兩個平面都是影子了
    if (mode == ML_RM_FULL_FAST) {
        const uint8_t temp = ML_EPD_TEMP_FAST;

        ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_TEMP_WRITE, &temp, 1), TAG, "WRITE_TEMP");   // 原廠：先寫溫度暫存器，再載 LUT
    }
    ESP_RETURN_ON_ERROR(ensure_lut(d, ml_epd_lut_of_mode(mode)), TAG, "lut");
    return activate(d, mode, BUSY_TIMEOUT_FULL_MS, "full refresh");
}

esp_err_t ssd1677_present_partial(ssd1677_t *d, const ml_rect *r)
{
    const uint8_t border = ML_EPD_BORDER_PARTIAL;
    const uint8_t *data;
    ml_rect whole = {0, 0, ML_PANEL_W, ML_PANEL_H};

    if (!d->in_edit || d->unsynced) {
        return ESP_ERR_INVALID_STATE;
    }
    d->in_edit = false;
    if (r == NULL || ml_region_bytes(r) == 0u) {
        r = &whole;
    }
    ESP_RETURN_ON_ERROR(wait_busy(d, BUSY_TIMEOUT_IDLE_MS, "before partial"), TAG, "busy before partial");
    ESP_RETURN_ON_ERROR(tx(d, ML_EPD_CMD_BORDER, &border, 1), TAG, "BORDER partial");   // 原廠 epaper_panel_prepare_for_partial；也排空前一筆 color 傳輸，之後才能動暫存
    data = region_data(d, r);
    if (data == NULL) {      // 視窗太大或沒有暫存：整面板寫入（原廠做法）
        r = &whole;
        data = d->frame;
    }
    ESP_RETURN_ON_ERROR(write_plane(d, ML_EPD_CMD_WRITE_BW, r, data, ml_region_bytes(r)), TAG, "0x24");
    ESP_RETURN_ON_ERROR(ensure_lut(d, ML_LUT_PARTIAL), TAG, "partial lut");
    d->pend = *r;            // 兩個平面這一塊還沒對齊：下一次 frame_begin 收尾
    d->pend_valid = true;
    return activate(d, ML_RM_PARTIAL, BUSY_TIMEOUT_PARTIAL_MS, "partial refresh");
}

esp_err_t ssd1677_present_gray(ssd1677_t *d, const uint8_t *lsb, const uint8_t *msb)
{
    const uint8_t ctrl1 = ML_EPD_CTRL1_NORMAL;
    uint8_t *tmp;
    esp_err_t e;

    if (lsb == NULL || msb == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    if (d->in_edit) {
        return ESP_ERR_INVALID_STATE;
    }
    tmp = heap_caps_malloc(ML_PANEL_BYTES, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);   // 兩個平面可能在 PSRAM：先拷進內部 DMA 緩衝再送（原廠 non_copy_mode 的做法）
    if (tmp == NULL) {
        return ESP_ERR_NO_MEM;
    }
    d->pend_valid = false;   // 下面兩個平面整個重寫，結尾再整個寫回影子
    d->unsynced = true;      // 寫回影子成功之前，兩個平面不是影子
    memcpy(tmp, lsb, ML_PANEL_BYTES);
    e = write_plane(d, ML_EPD_CMD_WRITE_BW, NULL, tmp, ML_PANEL_BYTES);
    if (e == ESP_OK) {
        e = spi_drain(d);   // 等 DMA 做完才能改 tmp
    }
    if (e == ESP_OK) {
        memcpy(tmp, msb, ML_PANEL_BYTES);
        e = write_plane(d, ML_EPD_CMD_WRITE_RED, NULL, tmp, ML_PANEL_BYTES);
    }
    if (e == ESP_OK) {
        e = ensure_lut(d, ML_LUT_GRAY);
    }
    if (e == ESP_OK) {
        e = tx(d, ML_EPD_CMD_CTRL1, &ctrl1, 1);   // 原廠：4 灰要用 RED 平面，勿旁路
    }
    if (e == ESP_OK) {
        e = activate(d, ML_RM_GRAY, BUSY_TIMEOUT_GRAY_MS, "gray refresh");
    }
    if (e == ESP_OK) {   // 原廠 cleanup：面板 RAM 回到黑白底，下一次刷新才有正確的「舊值」
        e = write_plane(d, ML_EPD_CMD_WRITE_RED, NULL, d->frame, ML_PANEL_BYTES);
        if (e == ESP_OK) {
            e = write_plane(d, ML_EPD_CMD_WRITE_BW, NULL, d->frame, ML_PANEL_BYTES);
        }
        if (e == ESP_OK) {
            e = spi_drain(d);
        }
        d->unsynced = e != ESP_OK;
    }
    if (e == ESP_OK) {
        e = ssd1677_power_down(d);   // 0xCC 刷完類比還開著：不留（原廠沒有，見 SOURCE.md 偏差 36）
    } else {
        (void)spi_drain(d);
    }
    heap_caps_free(tmp);
    return e;
}

uint32_t ssd1677_last_busy_ms(const ssd1677_t *d) { return d->last_busy_ms; }
uint32_t ssd1677_last_prep_ms(const ssd1677_t *d) { return d->last_prep_ms; }
uint32_t ssd1677_timeouts(const ssd1677_t *d) { return d->timeouts; }
