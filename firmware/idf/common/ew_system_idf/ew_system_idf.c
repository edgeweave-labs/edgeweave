/* ew_system 的 ESP-IDF 黏合。見 include/ew_system_idf.h。 */
#include "ew_system_idf.h"

#include "esp_crt_bundle.h"
#include "esp_heap_caps.h"
#include "esp_http_client.h"
#include "esp_netif.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_vfs_fat.h"
#include "ew_fonts.h"
#include <dirent.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#define UI_STACK_BYTES 24576

static const char *TAG = "sys";
#define SD_MOUNT "/sdcard"
static SemaphoreHandle_t s_mutex;
static SemaphoreHandle_t s_wake;
static ew_system *s_sys;
static int (*s_haptic)(int ms);

static int sys_haptic(void *ctx, int ms)
{
    (void)ctx;
    return s_haptic != NULL ? s_haptic(ms) : -1;
}
static ew_sysplat s_plat;
static void (*s_board_status)(void *ctx, ew_status *out);
static void *s_board_status_ctx;
static int (*s_board_power)(void *ctx, node_power_record *out);
static void *s_board_power_ctx;

/* 板子填它知道的（電量、Wi-Fi、開機次數…）；記憶體的數字每塊板子都一樣，在這裡補（板子沒填＝-1 才補）。heap_min 是開機以來內部 RAM 最低的剩餘。 */
static void sys_status(void *ctx, ew_status *out)
{
    (void)ctx;
    if (s_board_status != NULL) {
        s_board_status(s_board_status_ctx, out);
    }
    if (out->heap_min_kb < 0) {
        out->heap_min_kb = (int)(heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL) / 1024u);
    }
    if (out->psram_free_kb < 0) {
        out->psram_free_kb = (int)(heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / 1024u);
    }
}

static int sys_power(void *ctx, node_power_record *out)
{
    (void)ctx;
    return s_board_power != NULL ? s_board_power(s_board_power_ctx, out) : -1;
}

static uint32_t sys_now_ms(void *ctx)
{
    (void)ctx;
    return (uint32_t)(esp_timer_get_time() / 1000);
}

/* Lua heap、framebuffer 快照、緩衝都放 PSRAM（大東西不佔內部 RAM） */
static void *sys_alloc(void *ctx, void *ptr, size_t n)
{
    (void)ctx;
    if (n == 0) {
        heap_caps_free(ptr);
        return NULL;
    }
    return heap_caps_realloc(ptr, n, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
}

static void sys_log(void *ctx, const char *line)
{
    (void)ctx;
    ESP_LOGI(TAG, "%s", line);
}

static const ew_font *sys_font(void *ctx, int px)
{
    (void)ctx;
    return px >= 64 ? ew_fonts_digits() : ew_font_pick(ew_fonts_text(), px);
}

/* ---- sys 分區（FAT，wear levelling，掛在 /sys）：小工具快照與首頁版面。
 * 檔名用鍵的雜湊（8 個十六進位字元）：FAT 沒開長檔名也用得了，鍵（含 app 名稱）寫在檔案內容裡由上層管。
 * 掛不上（分區壞了、第一次格式化失敗）就沒有持久化：快照只活到重開機，其他功能照常。 */
#define SYS_MOUNT "/sys"
static int s_fat_ok;
static int s_sd_ok;                 /* SD 卡掛上了（cfg->sd_mount 成功）；只在開機時掛，沒有插拔偵測（這塊板子沒有卡偵測腳） */
static int (*s_sd_mount)(const char *mount);

static void sys_mount(void)
{
    esp_vfs_fat_mount_config_t cfg = {0};
    wl_handle_t wl = WL_INVALID_HANDLE;
    cfg.format_if_mount_failed = true;      /* 第一次開機分區是空的：格式化一次 */
    cfg.max_files = 8;                   /* 安裝（net task 寫暫存）與 app 載入（ui task 讀）同時開檔 */
    cfg.allocation_unit_size = 4096;
    const esp_err_t e = esp_vfs_fat_spiflash_mount_rw_wl(SYS_MOUNT, "sys", &cfg, &wl);
    s_fat_ok = e == ESP_OK;
    if (!s_fat_ok) {
        ESP_LOGW(TAG, "sys partition not mounted (%s): widget snapshots will not survive a reboot", esp_err_to_name(e));
    }
}

static void kv_path(const char *key, char *out, size_t cap)
{
    uint32_t h = 2166136261u;                /* FNV-1a */
    for (; *key != '\0'; ++key) {
        h = (h ^ (uint8_t)*key) * 16777619u;
    }
    snprintf(out, cap, SYS_MOUNT "/%08x", (unsigned)h);
}

static int sys_kv_get(void *ctx, const char *key, uint8_t *buf, size_t cap, size_t *len)
{
    (void)ctx;
    char path[40];
    if (!s_fat_ok) {
        return -1;
    }
    kv_path(key, path, sizeof(path));
    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        return -1;
    }
    const size_t n = fread(buf, 1, cap, f);
    const int more = fgetc(f) != EOF;        /* 放不下就當壞檔 */
    fclose(f);
    if (more) {
        return -1;
    }
    *len = n;
    return 0;
}

static int sys_kv_put(void *ctx, const char *key, const uint8_t *buf, size_t len)
{
    (void)ctx;
    char path[40];
    if (!s_fat_ok) {
        return -1;
    }
    kv_path(key, path, sizeof(path));
    FILE *f = fopen(path, "wb");
    if (f == NULL) {
        return -1;
    }
    const size_t n = fwrite(buf, 1, len, f);
    fclose(f);
    return n == len ? 0 : -1;
}

static int sys_kv_del(void *ctx, const char *key)
{
    (void)ctx;
    char path[40];
    if (!s_fat_ok) {
        return -1;
    }
    kv_path(key, path, sizeof(path));
    return remove(path);
}

/* ---- 儲存（ew_fs）：SD 卡（/sdcard）與內建儲存（sys 分區，/sys）都是掛好的 FAT，用 POSIX 呼叫讀寫；系統層給相對路徑（"apps/<id>/app.cbor"），這裡接在根後面。
 * app 資料夾與 .prev 的名字比 8.3 長，所以要開 FATFS 長檔名（sdkconfig.defaults 的 CONFIG_FATFS_LFN_HEAP）。 */
typedef struct {
    const char *root;
    int (*mounted)(void);
} posix_fs;

static int pf_path(const posix_fs *f, const char *rel, char *out, size_t cap)
{
    return snprintf(out, cap, "%s/%s", f->root, rel) < (int)cap ? 0 : -1;
}

static int pf_present(void *ctx)
{
    const posix_fs *f = (const posix_fs *)ctx;
    return f->mounted();
}

static int pf_list(void *ctx, const char *dir, ew_fs_visit visit, void *user)
{
    char p[160];
    DIR *d;
    struct dirent *e;

    if (pf_path((const posix_fs *)ctx, dir, p, sizeof(p)) != 0 || (d = opendir(p)) == NULL) {
        return -1;
    }
    while ((e = readdir(d)) != NULL) {
        char q[400];
        struct stat st;
        if (snprintf(q, sizeof(q), "%s/%s", p, e->d_name) >= (int)sizeof(q) || stat(q, &st) != 0) {
            continue;
        }
        if (visit(user, e->d_name, S_ISDIR(st.st_mode))) {
            break;
        }
    }
    closedir(d);
    return 0;
}

static int pf_stat(void *ctx, const char *path, int *is_dir, size_t *len)
{
    char p[160];
    struct stat st;

    if (pf_path((const posix_fs *)ctx, path, p, sizeof(p)) != 0 || stat(p, &st) != 0) {
        return -1;
    }
    *is_dir = S_ISDIR(st.st_mode);
    *len = S_ISDIR(st.st_mode) ? 0 : (size_t)st.st_size;
    return 0;
}

static int pf_read(void *ctx, const char *path, size_t offset, void *buf, size_t cap, size_t *len)
{
    char p[160];
    FILE *fp;
    size_t n;

    if (pf_path((const posix_fs *)ctx, path, p, sizeof(p)) != 0 || (fp = fopen(p, "rb")) == NULL) {
        return -1;
    }
    if (offset > 0 && fseek(fp, (long)offset, SEEK_SET) != 0) {
        fclose(fp);
        return -1;
    }
    n = fread(buf, 1, cap, fp);
    fclose(fp);
    *len = n;
    return 0;
}

static int pf_mkdir(void *ctx, const char *path)
{
    char p[160];

    if (pf_path((const posix_fs *)ctx, path, p, sizeof(p)) != 0) {
        return -1;
    }
    return mkdir(p, 0775) == 0 || errno == EEXIST ? 0 : -1;
}

static int pf_write(void *ctx, const char *path, size_t offset, const void *data, size_t len)
{
    char p[160];
    FILE *fp;
    size_t n = 0;

    if (pf_path((const posix_fs *)ctx, path, p, sizeof(p)) != 0) {
        return -1;
    }
    if (offset != 0) {                                  /* 接在檔尾：offset 要等於現在的大小 */
        struct stat st;
        if (stat(p, &st) != 0 || (size_t)st.st_size != offset) {
            return -1;
        }
    }
    fp = fopen(p, offset == 0 ? "wb" : "ab");
    if (fp == NULL) {
        return -1;
    }
    if (len > 0) {
        n = fwrite(data, 1, len, fp);
    }
    return fclose(fp) == 0 && n == len ? 0 : -1;
}

static int pf_rename(void *ctx, const char *from, const char *to)
{
    char a[160], b[160];

    if (pf_path((const posix_fs *)ctx, from, a, sizeof(a)) != 0 || pf_path((const posix_fs *)ctx, to, b, sizeof(b)) != 0) {
        return -1;
    }
    return rename(a, b);
}

static int pf_remove(void *ctx, const char *path)
{
    char p[160];

    if (pf_path((const posix_fs *)ctx, path, p, sizeof(p)) != 0) {
        return -1;
    }
    return unlink(p) == 0 || rmdir(p) == 0 ? 0 : -1;
}

/* 這個儲存的總量與已用（KB）。FAT 的剩餘簇數 FatFS 開機時從 FSInfo 讀進來、之後記著，所以通常不用掃 FAT；系統層也只在背景量測（resources.c）時才問，不在 app 的呼叫裡。 */
static int pf_space(void *ctx, uint32_t *total_kb, uint32_t *used_kb)
{
    const posix_fs *f = (const posix_fs *)ctx;
    uint64_t total = 0, free_b = 0;

    if (esp_vfs_fat_info(f->root, &total, &free_b) != ESP_OK || free_b > total) {
        return -1;
    }
    *total_kb = (uint32_t)(total / 1024u);
    *used_kb = (uint32_t)((total - free_b) / 1024u);
    return 0;
}

static int sd_mounted(void)
{
    return s_sd_ok;
}

static int sys_mounted(void)
{
    return s_fat_ok;
}

static posix_fs s_sd_fs = {SD_MOUNT, sd_mounted};
static posix_fs s_sys_fs = {SYS_MOUNT, sys_mounted};
static ew_fs s_fs_sd = {&s_sd_fs, pf_present, pf_list, pf_stat, pf_read, pf_mkdir, pf_write, pf_rename, pf_remove, pf_space};
static ew_fs s_fs_sys = {&s_sys_fs, pf_present, pf_list, pf_stat, pf_read, pf_mkdir, pf_write, pf_rename, pf_remove, pf_space};

/* 現在的 UTC 秒；系統時間還沒對過（SNTP／RTC 之前）就不可信 */
static int sys_epoch(void *ctx, int64_t *epoch_s)
{
    (void)ctx;
    const time_t t = time(NULL);
    if (t < 1700000000) {
        return -1;
    }
    *epoch_s = (int64_t)t;
    return 0;
}

/* ---- net.http（App 的網路請求）：esp_http_client，在 ui task 裡阻塞地送（一次一個，系統層排隊）。
 * 平台只負責「把請求送出去、把答案收回來」：Wi-Fi 現在沒有 IP 就回 offline（使用者在用的時候 Wi-Fi 是開著的；待機的同步窗口怎麼開由電源迴圈決定，
 * 之後的 4G、借網路也從這裡進來）。https 用內建的憑證包。答案只留 Content-Type、Content-Length、ETag、Last-Modified 四個標頭，內容最多 rq->max_bytes。 */
typedef struct {
    uint8_t *buf;
    size_t cap, len;
    int truncated;
    char headers[512];
    size_t hl;
    volatile const int *cancel;
    int64_t deadline_us;
    int stopped;                         /* 0 沒有、1 timeout、2 cancelled */
} http_ctx;

static int header_wanted(const char *k)
{
    static const char *const keep[] = {"Content-Type", "Content-Length", "ETag", "Last-Modified"};
    for (unsigned i = 0; i < sizeof(keep) / sizeof(keep[0]); ++i) {
        if (strcasecmp(k, keep[i]) == 0) {
            return 1;
        }
    }
    return 0;
}

static esp_err_t http_event(esp_http_client_event_t *e)
{
    http_ctx *c = (http_ctx *)e->user_data;

    if (c->cancel != NULL && *c->cancel) {
        c->stopped = 2;
        return ESP_FAIL;
    }
    if (esp_timer_get_time() > c->deadline_us) {
        c->stopped = 1;
        return ESP_FAIL;
    }
    if (e->event_id == HTTP_EVENT_ON_HEADER && e->header_key != NULL && e->header_value != NULL && header_wanted(e->header_key)) {
        const int n = snprintf(c->headers + c->hl, sizeof(c->headers) - c->hl, "%s%s: %s", c->hl > 0 ? "\n" : "", e->header_key, e->header_value);
        if (n > 0 && c->hl + (size_t)n < sizeof(c->headers)) {
            c->hl += (size_t)n;
        } else {
            c->headers[c->hl] = '\0';
        }
    } else if (e->event_id == HTTP_EVENT_ON_DATA && e->data != NULL && e->data_len > 0) {
        const size_t room = c->cap - c->len;
        const size_t take = (size_t)e->data_len < room ? (size_t)e->data_len : room;
        memcpy(c->buf + c->len, e->data, take);
        c->len += take;
        if (take < (size_t)e->data_len) {
            c->truncated = 1;
        }
    }
    return ESP_OK;
}

static esp_http_client_method_t http_method(const char *m)
{
    return strcmp(m, "POST") == 0 ? HTTP_METHOD_POST : strcmp(m, "PUT") == 0 ? HTTP_METHOD_PUT : strcmp(m, "PATCH") == 0 ? HTTP_METHOD_PATCH :
           strcmp(m, "DELETE") == 0 ? HTTP_METHOD_DELETE : strcmp(m, "HEAD") == 0 ? HTTP_METHOD_HEAD : HTTP_METHOD_GET;
}

static void http_fail(ew_http_resp *rs, const char *msg)
{
    snprintf(rs->err, sizeof(rs->err), "%s", msg);
}

static int sys_http(void *ctx, const ew_http_req *rq, uint8_t *buf, ew_http_resp *rs)
{
    (void)ctx;
    esp_netif_t *sta = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    esp_netif_ip_info_t ip;
    if (sta == NULL || esp_netif_get_ip_info(sta, &ip) != ESP_OK || ip.ip.addr == 0) {
        http_fail(rs, "offline: no network");
        return -1;
    }
    http_ctx c = {.buf = buf, .cap = rq->max_bytes, .cancel = rq->cancel, .deadline_us = esp_timer_get_time() + (int64_t)rq->timeout_ms * 1000};
    esp_http_client_config_t cfg = {0};
    cfg.url = rq->url;
    cfg.method = http_method(rq->method);
    cfg.timeout_ms = (int)rq->timeout_ms;
    cfg.event_handler = http_event;
    cfg.user_data = &c;
    cfg.crt_bundle_attach = esp_crt_bundle_attach;
    cfg.buffer_size = 1024;
    esp_http_client_handle_t cl = esp_http_client_init(&cfg);
    if (cl == NULL) {
        http_fail(rs, "busy: out of memory");
        return -1;
    }
    char *h = strdup(rq->headers);                 /* 一行一個 "Name: value"：切開設進去 */
    for (char *line = h, *save = NULL, *tok = h != NULL ? strtok_r(line, "\n", &save) : NULL; tok != NULL; tok = strtok_r(NULL, "\n", &save)) {
        char *colon = strchr(tok, ':');
        if (colon != NULL) {
            *colon = '\0';
            char *v = colon + 1;
            while (*v == ' ') {
                ++v;
            }
            esp_http_client_set_header(cl, tok, v);
        }
    }
    if (rq->body_len > 0) {
        esp_http_client_set_post_field(cl, (const char *)rq->body, (int)rq->body_len);
    }
    const esp_err_t err = esp_http_client_perform(cl);
    const int status = esp_http_client_get_status_code(cl);
    esp_http_client_cleanup(cl);
    free(h);
    if (c.stopped == 2) {
        http_fail(rs, "cancelled: the home key was pressed");
        return -1;
    }
    if (c.stopped == 1 || err == ESP_ERR_TIMEOUT) {
        snprintf(rs->err, sizeof(rs->err), "timeout: no answer in %u s", (unsigned)(rq->timeout_ms / 1000));
        return -1;
    }
    if (err != ESP_OK) {
        const char *why = esp_err_to_name(err);
        http_fail(rs, err == ESP_ERR_HTTP_CONNECT ? "offline: cannot connect" : (strstr(why, "TLS") != NULL || strstr(why, "MBEDTLS") != NULL) ? "tls: handshake failed" : "offline: request failed");
        return -1;
    }
    rs->status = status;
    rs->body_len = c.len;
    rs->truncated = c.truncated;
    snprintf(rs->headers, sizeof(rs->headers), "%s", c.headers);
    return 0;
}

static void sys_lock(void *ctx)
{
    (void)ctx;
    (void)xSemaphoreTake(s_mutex, portMAX_DELAY);
}

static void sys_unlock(void *ctx)
{
    (void)ctx;
    (void)xSemaphoreGive(s_mutex);
}

static void sys_wake(void *ctx)
{
    (void)ctx;
    (void)xSemaphoreGive(s_wake);     /* 二元號誌：已經給了就不會累積 */
}

static void sys_sleep_ms(void *ctx, int ms)
{
    (void)ctx;
    vTaskDelay(pdMS_TO_TICKS(ms) > 0 ? pdMS_TO_TICKS(ms) : 1);
}

static void ui_task(void *arg)
{
    (void)arg;
    const int64_t t0 = esp_timer_get_time();
    if (s_sd_mount != NULL) {                           /* 卡要先掛好：app 目錄在 ew_system_start 掃描 */
        s_sd_ok = s_sd_mount(SD_MOUNT) == 0;
        ESP_LOGI(TAG, "sd card: %s", s_sd_ok ? "mounted at " SD_MOUNT : "not mounted");
    }
    if (ew_system_start(s_sys) != 0) {
        ESP_LOGE(TAG, "no home app in this image");
    }
    ESP_LOGI(TAG, "home ready after %d ms; internal free %u", (int)((esp_timer_get_time() - t0) / 1000),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
    for (;;) {
        ew_system_step(s_sys);
        const int w = ew_system_wait_ms(s_sys);
        if (w != 0) {
            (void)xSemaphoreTake(s_wake, w < 0 ? portMAX_DELAY : pdMS_TO_TICKS(w) + 1);
        }
    }
}

ew_system *ew_system_idf_start(const ew_system_idf_cfg *cfg)
{
    if (s_sys != NULL || cfg == NULL || cfg->node == NULL) {
        return s_sys;
    }
    s_mutex = xSemaphoreCreateMutex();
    s_wake = xSemaphoreCreateBinary();
    if (s_mutex == NULL || s_wake == NULL || ew_fonts_init() != EW_FONT_OK) {
        if (s_mutex == NULL || s_wake == NULL) {
            ESP_LOGE(TAG, "cannot create the system layer locks");
            return NULL;
        }
        ESP_LOGW(TAG, "a built-in font failed its check; missing glyphs will be drawn as boxes");
    }
    memset(&s_plat, 0, sizeof(s_plat));
    s_plat.now_ms = sys_now_ms;
    s_plat.alloc = sys_alloc;
    s_plat.log = sys_log;
    s_plat.font_for_px = sys_font;
    s_board_status = cfg->status;
    s_board_status_ctx = cfg->status_ctx;
    s_board_power = cfg->power;
    s_board_power_ctx = cfg->status_ctx;
    s_plat.status = sys_status;
    s_plat.power = cfg->power != NULL ? sys_power : NULL;
    s_plat.ctx = cfg->status_ctx;       /* status、lock_load、lock_store 用；其他函式不看 ctx */
    s_plat.lock = sys_lock;
    s_plat.unlock = sys_unlock;
    s_plat.wake = sys_wake;
    s_plat.sleep_ms = sys_sleep_ms;     /* ui task 等 Hub 的綁定回覆時讓出 CPU（remote.c） */
    s_plat.shell = cfg->shell;
    s_plat.boot = cfg->boot;
    s_plat.lock_load = cfg->lock_load;
    s_plat.lock_store = cfg->lock_store;
    sys_mount();
    s_plat.kv_get = sys_kv_get;
    s_plat.kv_put = sys_kv_put;
    s_plat.kv_del = sys_kv_del;
    s_plat.epoch = sys_epoch;
    s_plat.http = sys_http;
    s_plat.haptic = cfg->haptic != NULL ? sys_haptic : NULL;       /* 板子沒有馬達就沒有 haptic.pulse */
    s_plat.fs[EW_STORE_SD] = cfg->sd_mount != NULL ? &s_fs_sd : NULL;   /* 板子沒有 SD 槽就沒有這個儲存 */
    s_plat.fs[EW_STORE_INTERNAL] = &s_fs_sys;
    s_sd_mount = cfg->sd_mount;
    s_haptic = cfg->haptic;
    s_sys = ew_system_new(&s_plat, cfg->node);
    if (s_sys == NULL) {
        ESP_LOGE(TAG, "cannot create the system layer (no PSRAM?)");
        return NULL;
    }
    if (xTaskCreate(ui_task, "ui", UI_STACK_BYTES, NULL, 5, NULL) != pdPASS) {
        ESP_LOGE(TAG, "cannot start the ui task");
        ew_system_free(s_sys);
        s_sys = NULL;
        return NULL;
    }
    return s_sys;
}
