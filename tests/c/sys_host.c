#define _POSIX_C_SOURCE 200809L
/*
 * edgeweave-sys-host：裝置端系統層（firmware/ew_system）在 Linux 上的模擬。
 * node_core（板子是 Metalio E-Ink 4，480×800）＋ew_system＋rt_core＋ew_font，都是裝置上同一份原始碼；
 * 假平台：沒有連線、framebuffer 在記憶體、時鐘是假的（命令推進）、輸入由 stdin 的腳本注入。
 * 每個命令印一行（或幾行）JSON，給 tests/test_ew_system.py 看。
 *
 *   start                       開首頁
 *   launch <id>                 把某個 app 換成前景
 *   key <left|middle|right|vol_up|vol_down|side> <down|up|click|long>
 *   touch <tap|down|move|up> <x> <y>
 *   step [ms]                   時鐘前進 ms 毫秒，然後把到期的事做完
 *   hub up|down                 Hub 連線狀態（沒有 --hub 的時候：只翻轉旗標，沒有真的連線；有 --hub 時連線狀態是真的，不要用）
 *   wifi up|down                Wi-Fi 狀態（預設 up；sys.status 的 wifi 欄位讀的就是它，ew_system_wifi_changed 通知系統層）
 *   boot <power_on|software|deep_sleep|crash|unknown>   下一次 reboot 的開機原因（預設 power_on）
 *   lock_saved <-1|0|1>         重開機前存下的鎖定狀態（預設：系統層自己存的，起始 -1＝不知道）
 *   lock                        印鎖定狀態：{"event":"lock","state":0 沒鎖／1 請求中／2 鎖著,"since":鎖定開始的時間,"saved":最後存的鎖定狀態}
 *   remote_show <scene 的十六進位 CBOR>   模擬 Hub 上的 app 送一張畫面來（經 scene_gate）
 *   sensor battery <百分比>
 *   power_add <T0> <T1> <T2> <T3> <睡著> <醒來次數> <Wi-Fi>   電源紀錄（plat.power）的累計值加上這些毫秒與次數；下過一次之後，醒著的時間不再照模擬時鐘算
 *   vbus 0|1                    電源紀錄的外部供電旗標（預設 0）
 *   lock_request                閒置政策請求鎖定（ew_system_request_lock）
 *   post_lock_request           同 lock_request，但只投遞、不處理（測「請求中」的鎖定狀態）
 *   power_click                 電源鍵短按（ew_system_power_click：沒鎖就鎖、鎖著或請求中就解）
 *   post_power_click            同 power_click，但只投遞、不處理（測連按的順序）
 *   power_wake                  電源鍵把 CPU 從 light sleep 叫醒（ew_system_power_wake：鎖著就解、沒鎖什麼都不做）
 *   timer_wake                  the power loop woke the CPU at a minute boundary (the lock screen draws its minute; the clock does not move)
 *   post_timer_wake            like timer_wake, but only posts it (no step): `busy` in info is 1 until the next step (the power loop must not sleep before)
 *   lock_pause 0|1              the power loop pauses (1) or resumes (0) the clock of the lock screen: --:-- instead of the time (ew_system_lock_pause_clock)
 *   lock_redraw                 a sync window ended: the lock screen app is started again (ew_system_lock_redraw)
 *   notify <kind> <標題>        系統發一則通知（ew_system_notify_post）
 *   ext <方法> <args 的十六進位 CBOR>   Hub 上的 app 經節點呼叫 ui.widget（直接呼叫 ew_system_ext_call）
 *   nodecall <能力 id> <方法> <args 的十六進位 CBOR>   經 node_core 的 dispatch（node_local_call）呼叫板子宣告的能力，印回覆的 result
 *   clock <epoch>|none          把現在的時間（sys.clock 與 plat.epoch）設成這個 UTC 秒，之後照 step 走；none＝時鐘還沒校準
 *   kv_put <分類> <名字> <十六進位>   直接塞一筆設定（鍵 set.<分類>.<名字>；測試壞資料）
 *   reboot                      重開機：系統層整個重建（持久的小設定 kv 留著），再開首頁
 *   check <decl 的十六進位 CBOR> <值的十六進位 CBOR>   一筆設定值驗證（和 tests/data/settings_vectors.json 比對）
 *   link wifi|cellular|borrow|none   用哪條網路（wifi 走 ew_system_wifi_changed；其他兩種之後由平台的 status 回報，這裡下一次讀狀態時生效）
 *   http_set <網址前綴> <狀態碼|err:代碼> <內容>   假的網路回覆（net.http 的 plat.http）：網址以前綴開頭就回這個（同一個前綴再設一次＝換掉）；err:timeout 之類＝失敗；沒有符合的回 dns。內容裡的 \n 換成換行
 *   apps                        目錄裡的 app：{"event":"apps","apps":[{"id","version","rev","src"（0 內建、1 SD、2 內建儲存）,"system","hidden","prev"}…]}
 *   storage_changed             ew_system_storage_changed（SD 插拔；平台偵測到之後呼叫）
 *   sd on|off                   SD 卡在不在（present；不會自己通知，要再下 storage_changed）
 *   install <方法> <args 的十六進位 CBOR>   Hub 經節點呼叫 sys.install（ew_system_ext_call）：印 {"event":"install","rc":0,"result":"<十六進位 CBOR>"}；之後照常 step，ui task 會做 commit／remove／rollback
 *   app_removed <id>            ew_system_app_removed
 *   sync_done <請求數> <失敗數>   電源迴圈那邊的同步窗口結束（ew_system_sync_done）
 *   lat_take                    ew_system_latency_take：印 {"event":"lat","entries":[{"kind","phase","hist":[…],"max"}…]}（只列有次數的；電源紀錄的 lat 就是這份）
 *   lat_commit                  ew_system_latency_commit：woke 送出之後歸零
 *   info                        狀態
 *   fb <路徑>                   把 framebuffer（每像素 1 byte 的調色盤索引）寫成檔案
 *   race_home <ms>              <ms> 毫秒後從另一個執行緒投遞左鍵（模擬 app 正忙的時候按 HOME），接著再下一個命令
 *   shutdown <user|low|low_notice> [time=月,日,時,分] [battery=百分比] [title=名稱] [todos=甲;乙] [keymap=default|vol_own] [work=工作區位元組] out=<路徑>
 *                               用韌體同一份程式畫關機畫面（user＝人按的、low＝電量過低關機、low_notice＝低電量提示），framebuffer 寫到 out
 *   quit
 * 選項：--hub PORT（真的連到 127.0.0.1:PORT 的 Hub：node_core 在另一條執行緒跑 node_run_cycle，和韌體的網路 task 一樣；向 Hub 借能力走真的 BorrowLink）、--token T、--name NAME（節點名稱，預設 sys-host）、
 *       --net（有網路提供者：net.http 出現）、--haptic（有震動馬達：haptic.pulse 出現；每次震動印一行 haptic 事件）、--epd-ms 局部毫秒 整頁毫秒（模擬面板刷新要這麼久：時鐘往前走，量互動延遲用）、--fonts DIR（t16.ewf、t28.ewf、t96.ewf）、--instr-limit N、--heap-limit N、--home ID、--factory none|ok|fail、
 *       --sd DIR（SD 卡的模擬：這個目錄是卡的根，apps/<id>/ 在它下面）、--internal DIR（內建儲存的模擬，同上）、--kv DIR（sys 分區的模擬：小工具快照與版面存成這個目錄裡的檔案；同一個目錄再開一次＝重開機）、--epoch N（開機時的 UTC 秒，預設 2026-11-24 14:05 UTC+8）
 */
#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <time.h>
#include <string.h>
#include <unistd.h>

#include "ew_system.h"
#include "metalio_shell.h"
#include "shutdown_screen.h"
#include "node_cbor.h"
#include "node_core.h"
#include "node_sha256.h"

#include BOARD_HEADER

static node N;
static uint8_t *FB;
static volatile uint32_t g_now = 1000u;
static int presents, full_presents, partial_presents, restarts, factory_calls, hub_up, wifi_ok = 1;
static int factory_mode = 1;      /* 1＝ok，0＝fail，-1＝沒有救援映像 */
static double battery = 55.0;
static ew_system *SYS;
static int g_lock_saved = -1;          /* 平台存的鎖定狀態（模擬重開機前最後的鎖定；-1＝不知道） */
static ew_font F16, F28, F96;
static const ew_font *text_ptrs[2];
static ew_font_set text_set = {text_ptrs, 0};
static int fonts_ok;
static const char *kv_dir;
static int64_t epoch0 = 1795500300;    /* 2026-11-24 14:05:00 UTC+8 */
static int kv_sets, clock_valid = 1;
static ew_sysplat SP;
static int link_cell, link_borrow;
static struct { char prefix[128]; char status[24]; char body[2048]; } HTTP_RULES[16];
static int n_http_rules;
static unsigned epd_partial_ms, epd_full_ms;     /* --epd-ms：模擬面板刷新要多久（g_now 往前走）；0＝不模擬（預設，行為照舊） */

static void jstr(const char *s)
{
    putchar('"');
    for (; *s; ++s) {
        if (*s == '"' || *s == '\\') { putchar('\\'); putchar(*s); }
        else if ((unsigned char)*s < 0x20) { printf("\\u%04x", (unsigned char)*s); }
        else { putchar(*s); }
    }
    putchar('"');
}

/* ---- 輸出：主執行緒（命令）直接印；node_core 的執行緒（--hub）印的行先排隊，主執行緒在每個命令開頭與 done 之前印出來（一行 JSON 不會被切開） */
static pthread_t g_main_th;
static pthread_mutex_t g_logmu = PTHREAD_MUTEX_INITIALIZER;
#define LOGQ 256
static char g_logq[LOGQ][400];
static unsigned g_logn;

static void jbuf(char *out, size_t cap, const char *s)
{
    size_t n = 0;
    for (; *s && n + 8 < cap; ++s) {
        if (*s == '"' || *s == '\\') { out[n++] = '\\'; out[n++] = *s; }
        else if ((unsigned char)*s < 0x20) { n += (size_t)snprintf(out + n, cap - n, "\\u%04x", (unsigned char)*s); }
        else { out[n++] = *s; }
    }
    out[n] = '\0';
}
static void flush_lines(void)
{
    unsigned i;
    pthread_mutex_lock(&g_logmu);
    for (i = 0; i < g_logn; ++i) { fputs(g_logq[i], stdout); }
    g_logn = 0;
    pthread_mutex_unlock(&g_logmu);
}
/* 一行事件（已經是完整的一行 JSON，含換行） */
static void emit_line(const char *line)
{
    if (pthread_equal(pthread_self(), g_main_th)) {
        flush_lines();
        fputs(line, stdout);
        return;
    }
    pthread_mutex_lock(&g_logmu);
    if (g_logn < LOGQ) { snprintf(g_logq[g_logn++], sizeof(g_logq[0]), "%s", line); }
    pthread_mutex_unlock(&g_logmu);
}
static void emit_log(const char *event, const char *text)
{
    char esc[300], line[400];
    jbuf(esc, sizeof(esc), text);
    snprintf(line, sizeof(line), "{\"event\":\"%s\",\"line\":\"%s\"}\n", event, esc);
    emit_line(line);
}

/* ---- node_core 的假平台（--hub 時連到真的 Hub：127.0.0.1 的 TCP，node_core 在另一條執行緒跑，和韌體的網路 task 一樣） */
static int g_hub_port, g_fd = -1;
static const char *g_hub_token = "", *g_name = "sys-host";
static volatile int g_quit;
static pthread_t g_net_th;
static pthread_mutex_t g_node_mu = PTHREAD_MUTEX_INITIALIZER, g_sys_mu = PTHREAD_MUTEX_INITIALIZER;
static void n_lock(void *c) { (void)c; pthread_mutex_lock(&g_node_mu); }
static void n_unlock(void *c) { (void)c; pthread_mutex_unlock(&g_node_mu); }
static void y_lock(void *c) { (void)c; pthread_mutex_lock(&g_sys_mu); }
static void y_unlock(void *c) { (void)c; pthread_mutex_unlock(&g_sys_mu); }
static void y_sleep(void *c, int ms) { struct timespec ts = {ms / 1000, (long)(ms % 1000) * 1000000L}; (void)c; nanosleep(&ts, NULL); }
static int p_connect(void *c)
{
    struct sockaddr_in a;
    int fd, one = 1;
    (void)c;
    if (g_hub_port == 0 || g_quit) { return -1; }
    fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) { return -1; }
    memset(&a, 0, sizeof(a));
    a.sin_family = AF_INET;
    a.sin_port = htons((uint16_t)g_hub_port);
    inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
    if (connect(fd, (struct sockaddr *)&a, sizeof(a)) != 0) { close(fd); return -1; }
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    g_fd = fd;
    return 0;
}
static int p_send(void *c, const uint8_t *b, size_t n)
{
    (void)c;
    while (n > 0) {
        const ssize_t w = send(g_fd, b, n, MSG_NOSIGNAL);
        if (w < 0) { if (errno == EINTR) { continue; } return -1; }
        b += w; n -= (size_t)w;
    }
    return 0;
}
static int p_recv(void *c, uint8_t *b, size_t cap, int t)
{
    fd_set rd;
    struct timeval tv = {t / 1000, (t % 1000) * 1000};
    int r;
    ssize_t n;
    (void)c;
    FD_ZERO(&rd);
    FD_SET(g_fd, &rd);
    r = select(g_fd + 1, &rd, NULL, NULL, &tv);
    if (r < 0) { return -1; }
    if (r == 0) { return NODE_RECV_TIMEOUT; }
    n = recv(g_fd, b, cap, 0);
    return n < 0 ? -1 : (int)n;
}
static void p_close(void *c)
{
    (void)c;
    if (g_fd >= 0) { close(g_fd); g_fd = -1; }
}
static uint32_t p_now(void *c) { (void)c; return g_now; }
static int p_random(void *c, void *b, size_t n) { (void)c; memset(b, 0xa5, n); return 0; }
static int p_present_ex(void *c, const uint8_t *fb, int w, int h, const node_present *info)
{
    (void)c; (void)fb; (void)w; (void)h;
    ++presents;
    if (info->partial) { ++partial_presents; } else { ++full_presents; }
    g_now += info->partial ? epd_partial_ms : epd_full_ms;     /* 同步刷新：呼叫端等到面板刷完（真機是 BUSY 輪詢） */
    {
        char line[200];
        snprintf(line, sizeof(line), "{\"event\":\"present\",\"partial\":%d,\"n\":%d,\"rect\":[%d,%d,%d,%d],\"fast\":%d}\n", info->partial, presents,
                 info->rect.x, info->rect.y, info->rect.w, info->rect.h, info->fast);
        emit_line(line);
    }
    return 0;
}
/* 小量持久資料放記憶體（真機是 NVS＋fbstore）：node_core 要靠存檔裡的舊畫面（"fb"）比出改變的外框，局部刷新才有得測 */
static struct { char key[16]; uint8_t data[200000]; int len; } MEM[4];
static int p_get(void *c, const char *k, void *b, size_t cap)
{
    int i;
    (void)c;
    for (i = 0; i < 4; ++i) {
        if (MEM[i].len > 0 && strcmp(MEM[i].key, k) == 0) {
            if ((size_t)MEM[i].len > cap) { return -1; }
            memcpy(b, MEM[i].data, (size_t)MEM[i].len);
            return MEM[i].len;
        }
    }
    return -1;
}
static int p_put(void *c, const char *k, const void *b, size_t n)
{
    int i, slot = -1;
    (void)c;
    if (n > sizeof(MEM[0].data) || strlen(k) >= sizeof(MEM[0].key)) { return -1; }
    for (i = 0; i < 4; ++i) {
        if (MEM[i].len > 0 && strcmp(MEM[i].key, k) == 0) { slot = i; break; }
        if (MEM[i].len == 0 && slot < 0) { slot = i; }
    }
    if (slot < 0) { return -1; }
    strcpy(MEM[slot].key, k);
    memcpy(MEM[slot].data, b, n);
    MEM[slot].len = (int)n;
    return 0;
}
static int p_sensor(void *c, int which, double *v)
{
    (void)c;
    if (which == NODE_SENSOR_BATTERY) { *v = battery; return 0; }
    if (which == NODE_SENSOR_BATTERY_MV) { *v = 3900.0; return 0; }
    return -1;
}
static int p_wake(void *c) { (void)c; return NODE_WAKE_FIRST_BOOT; }
static void p_sleep(void *c, uint32_t s) { (void)c; (void)s; }
static void p_log(void *c, const char *line)
{
    (void)c;
    emit_log("nodelog", line);
}
static int64_t cur_epoch(void) { return epoch0 + (int64_t)(g_now - 1000u) / 1000; }
static int p_clock(void *c, node_clock *out)
{
    time_t t = (time_t)(cur_epoch() + 480 * 60);
    struct tm tmv;
    (void)c;
    gmtime_r(&t, &tmv);
    out->epoch = cur_epoch();
    out->tz_offset_min = 480; out->y = tmv.tm_year + 1900; out->mo = tmv.tm_mon + 1; out->d = tmv.tm_mday;
    out->h = tmv.tm_hour; out->mi = tmv.tm_min; out->s = tmv.tm_sec; out->wday = tmv.tm_wday;
    out->source = clock_valid ? "rtc" : "none";
    return 0;
}
static int p_factory(void *c) { (void)c; ++factory_calls; return factory_mode == 1 ? 0 : -1; }
static void p_restart(void *c) { (void)c; ++restarts; emit_line("{\"event\":\"restart\"}\n"); }
static void on_publish(void *c, const char *cap, const char *data, const uint8_t *cbor, size_t len) { (void)c; ew_system_on_publish(SYS, cap, data, cbor, len); }
static int on_gate(void *c, int origin) { (void)c; return ew_system_scene_gate(SYS, origin); }
static void on_stash(void *c, const uint8_t *cbor, size_t len) { (void)c; ew_system_scene_stash(SYS, cbor, len); }
static int on_remote_next(void *c, node_remote_req *out) { (void)c; return SYS != NULL ? ew_system_remote_next(SYS, out) : 0; }
static void on_remote_done(void *c, uint32_t token, int ok, const uint8_t *res, size_t len, const char *error) { (void)c; if (SYS != NULL) { ew_system_remote_done(SYS, token, ok, res, len, error); } }
static void on_remote_data(void *c, uint64_t src, uint16_t topic, const uint8_t *cbor, size_t len) { (void)c; if (SYS != NULL) { ew_system_remote_data(SYS, src, topic, cbor, len); } }
static void on_hub_link(void *c, int up) { (void)c; hub_up = up; if (SYS != NULL) { ew_system_hub_changed(SYS, up); } }
static int on_ext(void *c, const char *kind, const char *method, const uint8_t *a, size_t an, uint8_t *out, size_t cap, size_t *len)
{
    (void)c;
    return ew_system_ext_call(SYS, kind, method, a, an, out, cap, len);
}

/* ---- ew_system 的假平台 */
static uint32_t s_now(void *c) { (void)c; return g_now; }
static void *s_alloc(void *c, void *ptr, size_t n)
{
    (void)c;
    if (n == 0) { free(ptr); return NULL; }
    return realloc(ptr, n);
}
static void s_log(void *c, const char *line)
{
    (void)c;
    emit_log("log", line);
}
static const ew_font *s_font(void *c, int px)
{
    (void)c;
    if (!fonts_ok) { return NULL; }
    return px >= 64 ? &F96 : ew_font_pick(&text_set, px);
}
static void s_status(void *c, ew_status *st)
{
    (void)c;
    st->wifi = wifi_ok;
    st->cellular = link_cell;
    st->borrowed = link_borrow;
    st->battery = (int)battery;
    st->boots = 7;
    st->reset = "software";
    st->heap_free_kb = 200;
    st->heap_min_kb = 88;
    st->psram_free_kb = 5632;
}

/* 電源紀錄（plat.power，和 woke.power 同一組計數）：自開機起的累計值。`power_add` 一次都沒下過的時候，醒著的時間照模擬時鐘算（全部在 T2：使用中），電量照 `sensor battery`，
 * 這樣 app 在模擬器上問 sys.status.power 就有合理的值；下過 power_add 之後只認明確給的數字（測試要精確的帳）。 */
static struct { uint32_t awake[4], asleep, wakes, wifi; int vbus, explicit_; } PW = {{0, 0, 0, 0}, 0, 0, 0, 0, 0};
static int s_power(void *c, node_power_record *o)
{
    unsigned i;
    (void)c;
    memset(o, 0, sizeof(*o));
    o->mv = 3900u;
    o->pct = (int)battery;
    o->vbus = PW.vbus;
    for (i = 0; i < 4; ++i) { o->awake_ms[i] = PW.awake[i]; }
    if (!PW.explicit_) { o->awake_ms[2] = g_now - 1000u; o->wifi_ms = g_now - 1000u; }
    o->asleep_ms = PW.asleep;
    o->wakes = PW.wakes;
    if (PW.explicit_) { o->wifi_ms = PW.wifi; }
    return 0;
}

static void kv_path(const char *key, char *out, size_t cap)
{
    size_t i, n = 0;
    n += (size_t)snprintf(out, cap, "%s/", kv_dir);
    for (i = 0; key[i] != '\0' && n + 2 < cap; ++i) { out[n++] = (key[i] == '/') ? '_' : key[i]; }
    out[n] = '\0';
}
static int s_kv_get(void *c, const char *key, uint8_t *buf, size_t cap, size_t *len)
{
    char path[600];
    FILE *fp;
    size_t n;
    (void)c;
    if (kv_dir == NULL) { return -1; }
    kv_path(key, path, sizeof(path));
    fp = fopen(path, "rb");
    if (fp == NULL) { return -1; }
    n = fread(buf, 1, cap, fp);
    fclose(fp);
    *len = n;
    return 0;
}
static int s_kv_put(void *c, const char *key, const uint8_t *buf, size_t len)
{
    char path[600];
    FILE *fp;
    (void)c;
    if (kv_dir == NULL) { return -1; }
    kv_path(key, path, sizeof(path));
    fp = fopen(path, "wb");
    if (fp == NULL) { return -1; }
    fwrite(buf, 1, len, fp);
    fclose(fp);
    ++kv_sets;
    return 0;
}
static int s_kv_del(void *c, const char *key)
{
    char path[600];
    (void)c;
    if (kv_dir == NULL) { return -1; }
    kv_path(key, path, sizeof(path));
    return remove(path);
}
static int s_lock_load(void *ctx) { (void)ctx; return g_lock_saved; }
static void s_lock_store(void *ctx, int locked) { (void)ctx; g_lock_saved = locked; }
static int s_epoch(void *c, int64_t *e) { (void)c; if (!clock_valid) { return -1; } *e = cur_epoch(); return 0; }

static int s_haptic(void *c, int ms)
{
    (void)c;
    printf("{\"event\":\"haptic\",\"ms\":%d}\n", ms);
    return 0;
}
static int s_http(void *c, const ew_http_req *rq, uint8_t *buf, ew_http_resp *rs)
{
    int i;
    (void)c;
    printf("{\"event\":\"http\",\"method\":\"%s\",\"url\":\"%s\",\"headers\":", rq->method, rq->url);
    jstr(rq->headers);
    printf(",\"body_len\":%zu,\"timeout_ms\":%u,\"max_bytes\":%zu,\"cancel\":%d}\n", rq->body_len, rq->timeout_ms, rq->max_bytes, *rq->cancel);
    for (i = 0; i < n_http_rules; ++i) {
        if (strncmp(rq->url, HTTP_RULES[i].prefix, strlen(HTTP_RULES[i].prefix)) == 0) {
            if (strncmp(HTTP_RULES[i].status, "err:", 4) == 0) {
                snprintf(rs->err, sizeof(rs->err), "%s: simulated", HTTP_RULES[i].status + 4);
                return -1;
            }
            rs->status = atoi(HTTP_RULES[i].status);
            rs->body_len = strlen(HTTP_RULES[i].body);
            rs->truncated = rs->body_len > rq->max_bytes;
            if (rs->truncated) { rs->body_len = rq->max_bytes; }
            memcpy(buf, HTTP_RULES[i].body, rs->body_len);
            snprintf(rs->headers, sizeof(rs->headers), "Content-Type: text/plain\nContent-Length: %zu", strlen(HTTP_RULES[i].body));
            g_now += 300;
            return 0;
        }
    }
    snprintf(rs->err, sizeof(rs->err), "dns: no such host");
    return -1;
}

static int load_file(const char *dir, const char *name, ew_font *f)
{
    char path[512];
    FILE *fp;
    long n;
    uint8_t *buf;

    snprintf(path, sizeof(path), "%s/%s", dir, name);
    fp = fopen(path, "rb");
    if (fp == NULL) { return -1; }
    fseek(fp, 0, SEEK_END);
    n = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    buf = (uint8_t *)malloc((size_t)n);
    if (buf == NULL || fread(buf, 1, (size_t)n, fp) != (size_t)n) { fclose(fp); return -1; }
    fclose(fp);
    return ew_font_open(f, buf, (size_t)n);
}

static int g_race_ms;
static void *race_thread(void *arg)
{
    (void)arg;
    struct timespec ts = {g_race_ms / 1000, (long)(g_race_ms % 1000) * 1000000L};
    nanosleep(&ts, NULL);
    ew_system_post_key(SYS, EW_PKEY_LEFT, EW_KEY_CLICK);
    return NULL;
}

static int pkey_of(const char *s)
{
    if (!strcmp(s, "left")) { return EW_PKEY_LEFT; }
    if (!strcmp(s, "middle")) { return EW_PKEY_MIDDLE; }
    if (!strcmp(s, "right")) { return EW_PKEY_RIGHT; }
    if (!strcmp(s, "vol_up")) { return EW_PKEY_VOL_UP; }
    if (!strcmp(s, "vol_down")) { return EW_PKEY_VOL_DOWN; }
    if (!strcmp(s, "side")) { return EW_PKEY_SIDE; }
    return -1;
}

static int hexv(char c)
{
    if (c >= '0' && c <= '9') { return c - '0'; }
    if (c >= 'a' && c <= 'f') { return c - 'a' + 10; }
    return -1;
}


/* check 命令：decl 與值都是 CBOR（Python 的 contract.cbor 編的）。decl 的欄位：kind、options、min、max、max_len */
extern int ew_setting_check_cbor(const ew_setting_decl *d, const uint8_t *val, size_t n);
static int hex_bytes(const char *hex, uint8_t *out, size_t cap)
{
    size_t n = 0, hl = strlen(hex);
    for (size_t q = 0; q + 1 < hl && n < cap; q += 2) { out[n++] = (uint8_t)(hexv(hex[q]) * 16 + hexv(hex[q + 1])); }
    return (int)n;
}
static int cmd_check(const char *a_hex, const char *v_hex)
{
    static uint8_t d[2048], v[2048];
    static char optbuf[8][64];
    static const char *opts[8];
    ew_setting_decl decl;
    int dn = hex_bytes(a_hex, d, sizeof(d)), vn = hex_bytes(v_hex, v, sizeof(v));
    ncbor_r r;
    uint64_t pairs, i;

    memset(&decl, 0, sizeof(decl));
    decl.unit = "";
    ncbor_r_init(&r, d, (size_t)dn);
    if (ncbor_r_map(&r, &pairs) != 0) { return -1; }
    for (i = 0; i < pairs; ++i) {
        const char *k; size_t kn;
        if (ncbor_r_text(&r, &k, &kn) != 0) { return -1; }
        if (kn == 4 && !memcmp(k, "kind", 4)) {
            const char *s; size_t n;
            if (ncbor_r_text(&r, &s, &n) != 0) { return -1; }
            decl.kind = !strncmp(s, "choice", n) ? EW_SET_CHOICE : !strncmp(s, "toggle", n) ? EW_SET_TOGGLE : !strncmp(s, "number", n) ? EW_SET_NUMBER : EW_SET_TEXT;
        } else if (kn == 7 && !memcmp(k, "options", 7)) {
            uint64_t cnt, j;
            if (ncbor_r_array(&r, &cnt) != 0) { return -1; }
            for (j = 0; j < cnt && j < 8; ++j) {
                const char *s; size_t n;
                if (ncbor_r_text(&r, &s, &n) != 0 || n >= 64) { return -1; }
                memcpy(optbuf[j], s, n); optbuf[j][n] = 0; opts[j] = optbuf[j];
            }
            decl.opts = opts; decl.nopts = (uint8_t)cnt;
        } else if (kn == 3 && !memcmp(k, "min", 3)) { int64_t x; if (ncbor_r_int(&r, &x) != 0) { return -1; } decl.min_i = (int32_t)x; }
        else if (kn == 3 && !memcmp(k, "max", 3)) { int64_t x; if (ncbor_r_int(&r, &x) != 0) { return -1; } decl.max_i = (int32_t)x; }
        else if (kn == 7 && !memcmp(k, "max_len", 7)) { int64_t x; if (ncbor_r_int(&r, &x) != 0) { return -1; } decl.max_len = (uint8_t)x; }
        else if (ncbor_r_skip(&r) != 0) { return -1; }
    }
    return ew_setting_check_cbor(&decl, v, (size_t)vn);
}

static void run_steps(void)
{
    int i;
    for (i = 0; i < 100; ++i) {
        ew_system_step(SYS);
        if (ew_system_wait_ms(SYS) != 0) { break; }
    }
}

static void cmd_shutdown(const char *line)
{
    char kind[32] = "", rest[512] = "", out[256] = "";
    ew_shutdown_info in;
    ew_shutdown_canvas cv;
    ew_shutdown_stats st;
    size_t work_cap = EW_SHUTDOWN_WORK_BYTES;
    uint8_t *fb, *work;
    int rc, mon = 0, day = 0, hour = 0, min = 0, i;
    char *tok, *save = NULL;

    memset(&in, 0, sizeof(in));
    in.battery_pct = -1;
    ew_system_keymap_get(SYS, &in.keymap);
    if (sscanf(line, "shutdown %31s %511[^\n]", kind, rest) < 1) { kind[0] = '\0'; }
    in.reason = !strcmp(kind, "low") ? EW_SHUTDOWN_LOW_BATTERY : EW_SHUTDOWN_USER;
    for (tok = strtok_r(rest, " ", &save); tok != NULL; tok = strtok_r(NULL, " ", &save)) {
        if (sscanf(tok, "time=%d,%d,%d,%d", &mon, &day, &hour, &min) == 4) {
            in.has_time = 1; in.mon = mon; in.day = day; in.hour = hour; in.min = min;
        } else if (!strncmp(tok, "title=", 6)) {
            static char title_buf[64];
            snprintf(title_buf, sizeof(title_buf), "%s", tok + 6);
            in.title = title_buf;
        } else if (!strncmp(tok, "battery=", 8)) {
            in.battery_pct = atoi(tok + 8);
        } else if (!strncmp(tok, "keymap=", 7)) {
            if (!strcmp(tok + 7, "vol_own")) { ew_keymap_vol_own(&EW_METALIO_SHELL.keys, &in.keymap); }
        } else if (!strncmp(tok, "work=", 5)) {
            work_cap = (size_t)strtoull(tok + 5, NULL, 10);
        } else if (!strncmp(tok, "out=", 4)) {
            snprintf(out, sizeof(out), "%s", tok + 4);
        } else if (!strncmp(tok, "todos=", 6)) {
            static char todo_buf[256];
            char *t2, *sv2 = NULL;
            snprintf(todo_buf, sizeof(todo_buf), "%s", tok + 6);
            for (t2 = strtok_r(todo_buf, ";", &sv2); t2 != NULL && in.todo_n < 8; t2 = strtok_r(NULL, ";", &sv2)) {
                if (in.todo_n < EW_SHUTDOWN_MAX_TODOS) { in.todos[in.todo_n] = t2; }
                ++in.todo_n;                       /* 超過三件也照實給：由畫面自己只印三件 */
            }
            if (in.todo_n > EW_SHUTDOWN_MAX_TODOS) { in.todo_n = EW_SHUTDOWN_MAX_TODOS; }
        }
    }
    fb = (uint8_t *)calloc(1, (size_t)EDGEWEAVE_BOARD.scene.width * (size_t)EDGEWEAVE_BOARD.scene.height);
    work = (uint8_t *)malloc(work_cap > 0 ? work_cap : 1);
    memset(&cv, 0, sizeof(cv));
    cv.spec = &EDGEWEAVE_BOARD.scene;
    cv.f16 = fonts_ok ? &F16 : NULL;
    cv.f28 = fonts_ok ? &F28 : NULL;
    cv.work = work;
    cv.work_cap = work_cap;
    cv.pixels = fb;
    cv.pixels_size = (size_t)EDGEWEAVE_BOARD.scene.width * (size_t)EDGEWEAVE_BOARD.scene.height;
    rc = !strcmp(kind, "low_notice") ? ew_lowbatt_render(&cv, in.battery_pct, &st) : ew_shutdown_render(&cv, &in, &st);
    if (rc == 0 && out[0] != '\0') {
        FILE *fp = fopen(out, "wb");
        if (fp != NULL) { fwrite(fb, 1, cv.pixels_size, fp); fclose(fp); }
    }
    printf("{\"event\":\"shutdown\",\"rc\":%d,\"weave\":%d,\"elements\":%u,\"missing\":%u,\"max_mask_w\":%u,\"max_mask_h\":%u,\"images\":0,\"work_used\":%u,\"wrote\":%d,\"labels\":[",
           rc, st.weave_code, st.elements, st.missing, st.max_mask_w, st.max_mask_h, st.work_used, rc == 0 && out[0] != '\0');
    for (i = 0; i < EW_SHUTDOWN_KEYS; ++i) {
        if (i > 0) { putchar(','); }
        jstr(ew_shutdown_key_label(&in.keymap, i));
    }
    printf("],\"texts\":[");
    {
        char *tx, *sv = NULL, joined[1024];
        int first = 1;
        snprintf(joined, sizeof(joined), "%s", st.texts);
        for (tx = strtok_r(joined, "\n", &sv); tx != NULL; tx = strtok_r(NULL, "\n", &sv)) {
            if (!first) { putchar(','); }
            first = 0;
            jstr(tx);
        }
    }
    printf("]}\n");
    free(fb);
    free(work);
}

/* ---- 儲存的模擬（ew_fs）：一個目錄當根，SD 與內建儲存各一個；SD 可以用 `sd off` 拔掉 */
typedef struct { char root[512]; int present; } hostfs;
static hostfs HFS[EW_STORE_COUNT];
static ew_fs EFS[EW_STORE_COUNT];

static int hf_path(const hostfs *h, const char *rel, char *out, size_t cap)
{
    return snprintf(out, cap, "%s/%s", h->root, rel) < (int)cap ? 0 : -1;
}
static int hf_present(void *c) { return ((hostfs *)c)->present; }
static int hf_list(void *c, const char *dir, ew_fs_visit visit, void *user)
{
    char p[1024];
    DIR *d;
    struct dirent *e;
    if (hf_path((hostfs *)c, dir, p, sizeof(p)) != 0 || (d = opendir(p)) == NULL) { return -1; }
    while ((e = readdir(d)) != NULL) {
        char q[1400];
        struct stat st;
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) { continue; }
        snprintf(q, sizeof(q), "%s/%s", p, e->d_name);
        if (stat(q, &st) != 0) { continue; }
        if (visit(user, e->d_name, S_ISDIR(st.st_mode))) { break; }
    }
    closedir(d);
    return 0;
}
static int hf_stat(void *c, const char *path, int *is_dir, size_t *len)
{
    char p[1024];
    struct stat st;
    if (hf_path((hostfs *)c, path, p, sizeof(p)) != 0 || stat(p, &st) != 0) { return -1; }
    *is_dir = S_ISDIR(st.st_mode);
    *len = S_ISDIR(st.st_mode) ? 0 : (size_t)st.st_size;
    return 0;
}
static int hf_read(void *c, const char *path, size_t off, void *buf, size_t cap, size_t *len)
{
    char p[1024];
    FILE *f;
    size_t n;
    if (hf_path((hostfs *)c, path, p, sizeof(p)) != 0 || (f = fopen(p, "rb")) == NULL) { return -1; }
    if (fseek(f, (long)off, SEEK_SET) != 0) { fclose(f); return -1; }
    n = fread(buf, 1, cap, f);
    fclose(f);
    *len = n;
    return 0;
}
static int hf_mkdir(void *c, const char *path)
{
    char p[1024];
    if (hf_path((hostfs *)c, path, p, sizeof(p)) != 0) { return -1; }
    return mkdir(p, 0755) == 0 || errno == EEXIST ? 0 : -1;
}
static int hf_write(void *c, const char *path, size_t off, const void *data, size_t len)
{
    char p[1024];
    FILE *f;
    struct stat st;
    size_t n;
    if (hf_path((hostfs *)c, path, p, sizeof(p)) != 0) { return -1; }
    if (off != 0 && (stat(p, &st) != 0 || (size_t)st.st_size != off)) { return -1; }
    f = fopen(p, off == 0 ? "wb" : "ab");
    if (f == NULL) { return -1; }
    n = len > 0 ? fwrite(data, 1, len, f) : 0;
    return fclose(f) == 0 && n == len ? 0 : -1;
}
static int hf_rename(void *c, const char *from, const char *to)
{
    char a[1024], b[1024];
    if (hf_path((hostfs *)c, from, a, sizeof(a)) != 0 || hf_path((hostfs *)c, to, b, sizeof(b)) != 0) { return -1; }
    return rename(a, b);
}
static int hf_remove(void *c, const char *path)
{
    char p[1024];
    if (hf_path((hostfs *)c, path, p, sizeof(p)) != 0) { return -1; }
    return remove(p);
}
/* 空間：總量是模擬的卡與分區（SD 30 GB；內建儲存和 Metalio 的 sys 分區一樣 0x548000 位元組），已用是這個資料夾裡全部檔案的大小（每個檔案進位到 4 KB 的簇） */
static uint32_t hf_used_kb(const char *dir)
{
    DIR *d = opendir(dir);
    struct dirent *e;
    uint32_t kb = 0;

    if (d == NULL) { return 0; }
    while ((e = readdir(d)) != NULL) {
        char q[1400];
        struct stat st;
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) { continue; }
        snprintf(q, sizeof(q), "%s/%s", dir, e->d_name);
        if (stat(q, &st) != 0) { continue; }
        kb += S_ISDIR(st.st_mode) ? 4u + hf_used_kb(q) : (uint32_t)(((uint64_t)st.st_size + 4095u) / 4096u) * 4u;
    }
    closedir(d);
    return kb;
}
static int hf_space(void *c, uint32_t *total_kb, uint32_t *used_kb)
{
    hostfs *h = (hostfs *)c;
    *total_kb = h == &HFS[EW_STORE_SD] ? 31457280u : 5408u;
    *used_kb = hf_used_kb(h->root);
    return 0;
}
static void hf_setup(int which, const char *root)
{
    snprintf(HFS[which].root, sizeof(HFS[which].root), "%s", root);
    HFS[which].present = 1;
    EFS[which] = (ew_fs){&HFS[which], hf_present, hf_list, hf_stat, hf_read, hf_mkdir, hf_write, hf_rename, hf_remove, hf_space};
    SP.fs[which] = &EFS[which];
}

/* node_core 的網路 task：連線、服務，結束了（Hub 斷了）隔一下再連；和韌體的 app_main 一樣 */
static void *net_thread(void *arg)
{
    (void)arg;
    while (!g_quit) {
        struct timespec ts = {0, 150 * 1000000L};
        (void)node_run_cycle(&N);
        nanosleep(&ts, NULL);
    }
    return NULL;
}

int main(int argc, char **argv)
{
    const char *sd_root = NULL, *internal_root = NULL;
    node_config cfg;
    node_platform plat;
    ew_sysplat sp;
    size_t fb_bytes = node_fb_needed(&EDGEWEAVE_BOARD);
    char *line = NULL;
    size_t cap = 0;
    const char *fonts = NULL;
    int i;

    memset(&sp, 0, sizeof(sp));
    for (i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--fonts") && i + 1 < argc) { fonts = argv[++i]; }
        else if (!strcmp(argv[i], "--instr-limit") && i + 1 < argc) { sp.instr_limit = strtoull(argv[++i], NULL, 10); }
        else if (!strcmp(argv[i], "--heap-limit") && i + 1 < argc) { sp.heap_limit = (size_t)strtoull(argv[++i], NULL, 10); }
        else if (!strcmp(argv[i], "--home") && i + 1 < argc) { sp.home_id = argv[++i]; }
        else if (!strcmp(argv[i], "--kv") && i + 1 < argc) { kv_dir = argv[++i]; }
        else if (!strcmp(argv[i], "--sd") && i + 1 < argc) { sd_root = argv[++i]; }
        else if (!strcmp(argv[i], "--internal") && i + 1 < argc) { internal_root = argv[++i]; }
        else if (!strcmp(argv[i], "--hub") && i + 1 < argc) { g_hub_port = atoi(argv[++i]); }
        else if (!strcmp(argv[i], "--token") && i + 1 < argc) { g_hub_token = argv[++i]; }
        else if (!strcmp(argv[i], "--name") && i + 1 < argc) { g_name = argv[++i]; }
        else if (!strcmp(argv[i], "--net")) { sp.http = s_http; }
        else if (!strcmp(argv[i], "--haptic")) { sp.haptic = s_haptic; }
        else if (!strcmp(argv[i], "--epd-ms") && i + 2 < argc) { epd_partial_ms = (unsigned)atoi(argv[i + 1]); epd_full_ms = (unsigned)atoi(argv[i + 2]); i += 2; }
        else if (!strcmp(argv[i], "--epoch") && i + 1 < argc) { epoch0 = (int64_t)strtoll(argv[++i], NULL, 10); }
        else if (!strcmp(argv[i], "--factory") && i + 1 < argc) {
            ++i;
            factory_mode = !strcmp(argv[i], "ok") ? 1 : (!strcmp(argv[i], "fail") ? 0 : -1);
        }
    }
    if (fonts != NULL && load_file(fonts, "t16.ewf", &F16) == 0 && load_file(fonts, "t28.ewf", &F28) == 0 &&
        load_file(fonts, "t96.ewf", &F96) == 0) {
        text_ptrs[0] = &F16;
        text_ptrs[1] = &F28;
        text_set.n = 2;
        fonts_ok = 1;
    }
    node_config_defaults(&cfg);
    cfg.board = &EDGEWEAVE_BOARD;
    cfg.name = g_name;
    cfg.token = g_hub_token;
    cfg.awake_forever = 1;
    cfg.offline_after = 0xffffffffu;       /* Hub 不在的時候不要在畫面上畫離線標記：測試看的是 app 的畫面 */
    cfg.fw_version = "v0.0.0-test";
    memset(&plat, 0, sizeof(plat));
    plat.net_connect = p_connect; plat.net_send = p_send; plat.net_recv = p_recv; plat.net_close = p_close;
    plat.now_ms = p_now; plat.random = p_random; plat.display_present_ex = p_present_ex;
    plat.store_get = p_get; plat.store_put = p_put; plat.read_sensor = p_sensor; plat.wake_reason = p_wake;
    plat.deep_sleep = p_sleep; plat.log = p_log;
    plat.on_publish = on_publish; plat.scene_gate = on_gate; plat.scene_stash = on_stash;
    if (g_hub_port != 0) {                 /* 真的連到 Hub：node_core 在自己的執行緒，兩邊都要有鎖 */
        plat.lock = n_lock; plat.unlock = n_unlock;
        plat.remote_next = on_remote_next; plat.remote_done = on_remote_done; plat.remote_data = on_remote_data; plat.hub_link = on_hub_link;
    }
    if (factory_mode != -1) { plat.ota_boot_factory = p_factory; }
    plat.restart = p_restart;
    plat.clock_now = p_clock;
    plat.ext_call = on_ext;
    FB = (uint8_t *)calloc(1, fb_bytes);
    if (FB == NULL || node_init(&N, &cfg, &plat, FB, fb_bytes) != 0) {
        fprintf(stderr, "init failed\n");
        return 4;
    }
    sp.now_ms = s_now; sp.alloc = s_alloc; sp.log = s_log; sp.font_for_px = s_font; sp.status = s_status;
    sp.shell = &EW_METALIO_SHELL;
    sp.power = s_power;
    sp.kv_get = s_kv_get; sp.kv_put = s_kv_put; sp.kv_del = s_kv_del; sp.epoch = s_epoch;
    sp.boot = EW_BOOT_POWER_ON; sp.lock_load = s_lock_load; sp.lock_store = s_lock_store;
    if (sd_root != NULL) { hf_setup(EW_STORE_SD, sd_root); sp.fs[EW_STORE_SD] = SP.fs[EW_STORE_SD]; }
    if (internal_root != NULL) { hf_setup(EW_STORE_INTERNAL, internal_root); sp.fs[EW_STORE_INTERNAL] = SP.fs[EW_STORE_INTERNAL]; }
    if (g_hub_port != 0) { sp.lock = y_lock; sp.unlock = y_unlock; sp.sleep_ms = y_sleep; }
    SP = sp;
    g_main_th = pthread_self();
    SYS = ew_system_new(&sp, &N);
    if (SYS == NULL) {
        fprintf(stderr, "ew_system_new failed\n");
        return 5;
    }
    printf("{\"event\":\"ready\",\"fonts\":%d}\n", fonts_ok);
    fflush(stdout);
    if (g_hub_port != 0 && pthread_create(&g_net_th, NULL, net_thread, NULL) != 0) {
        fprintf(stderr, "cannot start the node thread\n");
        return 6;
    }
    while (getline(&line, &cap, stdin) > 0) {
        char a[64], b[64];
        int x = 0, y = 0;

        line[strcspn(line, "\r\n")] = '\0';
        flush_lines();
        if (!strcmp(line, "quit")) {
            break;
        }
        if (!strcmp(line, "start")) {
            (void)ew_system_start(SYS);
            run_steps();
        } else if (sscanf(line, "launch %63s", a) == 1) {
            ew_system_launch(SYS, a);
            run_steps();
        } else if (sscanf(line, "key %63s %63s", a, b) == 2) {
            const int k = pkey_of(a);
            const int code = !strcmp(b, "down") ? EW_KEY_DOWN : !strcmp(b, "up") ? EW_KEY_UP : !strcmp(b, "click") ? EW_KEY_CLICK : EW_KEY_LONG;
            if (k >= 0) { ew_system_post_key(SYS, k, code); }
            run_steps();
        } else if (sscanf(line, "race_home %d", &x) == 1) {
            pthread_t th;
            g_race_ms = x;
            if (pthread_create(&th, NULL, race_thread, NULL) == 0) { pthread_detach(th); }
        } else if (sscanf(line, "touch %63s %d %d", a, &x, &y) == 3) {
            const int kind = !strcmp(a, "tap") ? 1 : !strcmp(a, "down") ? 2 : !strcmp(a, "move") ? 3 : 4;
            ew_system_post_touch(SYS, kind, x, y);
            run_steps();
        } else if (!strncmp(line, "step", 4)) {
            const int ms = atoi(line + 4);
            g_now += (uint32_t)(ms > 0 ? ms : 0);
            run_steps();
        } else if (sscanf(line, "hub %63s", a) == 1) {
            hub_up = !strcmp(a, "up");
            ew_system_hub_changed(SYS, hub_up);
            run_steps();
        } else if (sscanf(line, "wifi %63s", a) == 1) {
            wifi_ok = !strcmp(a, "up");
            ew_system_wifi_changed(SYS, wifi_ok);
            run_steps();
        } else if (sscanf(line, "boot %63s", a) == 1) {
            SP.boot = !strcmp(a, "power_on") ? EW_BOOT_POWER_ON : !strcmp(a, "software") ? EW_BOOT_SOFTWARE : !strcmp(a, "deep_sleep") ? EW_BOOT_DEEP_SLEEP : !strcmp(a, "crash") ? EW_BOOT_CRASH : EW_BOOT_UNKNOWN;
        } else if (sscanf(line, "lock_saved %d", &x) == 1) {
            g_lock_saved = x;
        } else if (!strcmp(line, "lock")) {
            uint32_t since = 0;
            const int st = ew_system_lock_state(SYS, &since);
            printf("{\"event\":\"lock\",\"state\":%d,\"since\":%u,\"saved\":%d}\n", st, (unsigned)since, g_lock_saved);
        } else if (sscanf(line, "link %63s", a) == 1) {
            const int was_other = link_cell || link_borrow;
            link_cell = !strcmp(a, "cellular");
            link_borrow = !strcmp(a, "borrow");
            wifi_ok = !strcmp(a, "wifi");
            ew_system_wifi_changed(SYS, wifi_ok);
            if (was_other != (link_cell || link_borrow)) { ew_system_link_changed(SYS); }
            run_steps();
        } else if (!strncmp(line, "http_set ", 9)) {
            char prefix[128], status[24];
            int off = 0;
            if (sscanf(line + 9, "%127s %23s %n", prefix, status, &off) >= 2) {
                const char *body = line + 9 + off;
                char *dst;
                int slot = n_http_rules, r;
                for (r = 0; r < n_http_rules; ++r) {                 /* 同一個前綴再設一次＝換掉原來的 */
                    if (strcmp(HTTP_RULES[r].prefix, prefix) == 0) { slot = r; }
                }
                if (slot < 16) {
                    snprintf(HTTP_RULES[slot].prefix, sizeof(HTTP_RULES[0].prefix), "%s", prefix);
                    snprintf(HTTP_RULES[slot].status, sizeof(HTTP_RULES[0].status), "%s", status);
                    dst = HTTP_RULES[slot].body;
                    for (; *body != '\0' && dst < HTTP_RULES[slot].body + sizeof(HTTP_RULES[0].body) - 1; ++body) {
                        if (body[0] == '\\' && body[1] == 'n') { *dst++ = '\n'; ++body; } else { *dst++ = *body; }
                    }
                    *dst = '\0';
                    if (slot == n_http_rules) { ++n_http_rules; }
                }
            }
        } else if (!strcmp(line, "apps")) {
            unsigned k;
            ew_app_info ai;
            printf("{\"event\":\"apps\",\"apps\":[");
            for (k = 0; ew_system_app_info(SYS, k, &ai); ++k) {
                printf("%s{\"id\":", k ? "," : "");
                jstr(ai.id);
                printf(",\"version\":");
                jstr(ai.version);
                printf(",\"rev\":");
                jstr(ai.rev);
                printf(",\"src\":%d,\"system\":%d,\"hidden\":%d,\"prev\":%d}", ai.src, ai.system, ai.hidden, ai.has_prev);
            }
            printf("]}\n");
        } else if (!strcmp(line, "storage_changed")) {
            ew_system_storage_changed(SYS);
            run_steps();
        } else if (sscanf(line, "sd %63s", a) == 1) {
            HFS[EW_STORE_SD].present = !strcmp(a, "on");
        } else if (sscanf(line, "install %63s %*s", a) == 1) {
            char hex[400000];
            uint8_t *args = (uint8_t *)malloc(200000), *res = (uint8_t *)malloc(4096);
            size_t an = 0, rn = 0, h;
            int rc;
            if (sscanf(line, "install %63s %399999s", a, hex) != 2) { hex[0] = '\0'; }
            for (h = 0; hex[h] != '\0' && hex[h + 1] != '\0' && an < 200000; h += 2) {
                unsigned v;
                sscanf(hex + h, "%2x", &v);
                args[an++] = (uint8_t)v;
            }
            rc = ew_system_ext_call(SYS, "sys.install", a, args, an, res, 4096, &rn);
            printf("{\"event\":\"install\",\"rc\":%d,\"result\":\"", rc);
            for (h = 0; rc == 0 && h < rn; ++h) { printf("%02x", res[h]); }
            printf("\"}\n");
            free(args);
            free(res);
        } else if (sscanf(line, "app_removed %63s", a) == 1) {
            ew_system_app_removed(SYS, a);
            run_steps();
        } else if (sscanf(line, "sync_done %d %d", &x, &y) == 2) {
            ew_system_sync_done(SYS, x, y);
            run_steps();
        } else if (sscanf(line, "sensor battery %d", &x) == 1) {
            battery = x;
        } else if (!strncmp(line, "clock ", 6)) {
            if (!strcmp(line + 6, "none")) {
                clock_valid = 0;
            } else {
                clock_valid = 1;
                epoch0 = (int64_t)strtoll(line + 6, NULL, 10) - (int64_t)(g_now - 1000u) / 1000;   /* 現在就是這個時間，之後照時鐘走 */
            }
        } else if (!strncmp(line, "kv_put ", 7)) {
            static uint8_t blob[EW_KV_MAX];
            char ns[16], key[40], hex[2 * EW_KV_MAX + 2];
            if (sscanf(line + 7, "%15s %39s %2047s", ns, key, hex) == 3) {
                const int n = hex_bytes(hex, blob, sizeof(blob));
                char full[80];
                snprintf(full, sizeof(full), "set.%s.%s", ns, key);
                (void)s_kv_put(NULL, full, blob, (size_t)n);
            }
        } else if (!strncmp(line, "power_add ", 10)) {
            unsigned t0, t1, t2, t3, as, wk, wf;
            if (sscanf(line + 10, "%u %u %u %u %u %u %u", &t0, &t1, &t2, &t3, &as, &wk, &wf) == 7) {
                PW.awake[0] += t0; PW.awake[1] += t1; PW.awake[2] += t2; PW.awake[3] += t3;
                PW.asleep += as; PW.wakes += wk; PW.wifi += wf;
                PW.explicit_ = 1;
            }
        } else if (sscanf(line, "vbus %d", &x) == 1) {
            PW.vbus = x != 0;
        } else if (!strcmp(line, "reboot")) {
            memset(&PW.awake, 0, sizeof(PW.awake));        /* 累計值是自開機起的：重開機歸零 */
            PW.asleep = PW.wakes = PW.wifi = 0;
            ew_system_free(SYS);
            SYS = ew_system_new(&SP, &N);
            if (SYS == NULL) { fprintf(stderr, "ew_system_new failed after reboot\n"); return 5; }
            (void)ew_system_start(SYS);
            run_steps();
        } else if (!strncmp(line, "check ", 6)) {
            char *h1 = line + 6, *h2 = strchr(h1, ' ');
            int ok = -1;
            if (h2 != NULL) { *h2++ = 0; ok = cmd_check(h1, h2); }
            printf("{\"event\":\"check\",\"ok\":%d}\n", ok);
        } else if (!strncmp(line, "remote_show ", 12)) {
            static uint8_t scene[NODE_RPC_MAX];
            const char *hex = line + 12;
            size_t n = 0, hl = strlen(hex);
            for (size_t q = 0; q + 1 < hl && n < sizeof(scene); q += 2) { scene[n++] = (uint8_t)(hexv(hex[q]) * 16 + hexv(hex[q + 1])); }
            if (ew_system_scene_gate(SYS, NODE_ORIGIN_REMOTE) == NODE_GATE_STASH) {
                ew_system_scene_stash(SYS, scene, n);
                printf("{\"event\":\"remote_show\",\"stashed\":1}\n");
            } else {
                static uint8_t args[NODE_RPC_MAX + 16], out[4096];
                size_t olen = 0;
                args[0] = 0xa1; args[1] = 0x65; memcpy(args + 2, "scene", 5);
                memcpy(args + 7, scene, n);
                (void)node_local_call(&N, "screen", "show", args, 7 + n, out, sizeof(out), &olen);
                printf("{\"event\":\"remote_show\",\"stashed\":0}\n");
            }
        } else if (!strcmp(line, "lock_request")) {
            ew_system_request_lock(SYS);
            run_steps();
        } else if (!strcmp(line, "post_lock_request")) {
            ew_system_request_lock(SYS);
        } else if (!strcmp(line, "power_click")) {
            ew_system_power_click(SYS);
            run_steps();
        } else if (!strcmp(line, "post_power_click")) {
            ew_system_power_click(SYS);
        } else if (!strcmp(line, "power_wake")) {
            ew_system_power_wake(SYS);
            run_steps();
        } else if (!strcmp(line, "timer_wake")) {
            ew_system_timer_wake(SYS);
            run_steps();
        } else if (!strcmp(line, "post_timer_wake")) {
            ew_system_timer_wake(SYS);
        } else if (sscanf(line, "lock_pause %d", &x) == 1) {
            ew_system_lock_pause_clock(SYS, x);
            run_steps();
        } else if (!strcmp(line, "lock_redraw")) {
            ew_system_lock_redraw(SYS);
            run_steps();
        } else if (!strncmp(line, "notify ", 7)) {
            char kind[32], title[96];
            if (sscanf(line + 7, "%31s %95[^\n]", kind, title) == 2) { ew_system_notify_post(SYS, kind, title, ""); }
            run_steps();
        } else if (!strncmp(line, "ext ", 4)) {
            char method[64];
            static uint8_t args[NODE_RPC_MAX], res[512];
            size_t n = 0, rn = 0, hl;
            const char *hex;
            int rc;
            if (sscanf(line + 4, "%63s", method) == 1 && (hex = strchr(line + 4, ' ')) != NULL) {
                hl = strlen(hex + 1);
                for (size_t q = 0; q + 1 < hl && n < sizeof(args); q += 2) { args[n++] = (uint8_t)(hexv(hex[1 + q]) * 16 + hexv(hex[2 + q])); }
                rc = ew_system_ext_call(SYS, "ui.widget", method, args, n, res, sizeof(res), &rn);
                printf("{\"event\":\"ext\",\"rc\":%d,\"result\":\"", rc);
                for (size_t q = 0; rc == 0 && q < rn; ++q) { printf("%02x", res[q]); }
                printf("\"}\n");
            }
            run_steps();
        } else if (!strncmp(line, "nodecall ", 9)) {
            char capid[64], method[64];
            static uint8_t args[NODE_RPC_MAX], res[2048];
            size_t n = 0, rn = 0;
            const char *p = line + 9;
            int rc = -9;
            if (sscanf(p, "%63s %63s", capid, method) == 2) {
                const char *hex = strchr(p, ' ');
                hex = hex != NULL ? strchr(hex + 1, ' ') : NULL;
                if (hex != NULL) {
                    const size_t hl = strlen(hex + 1);
                    for (size_t q = 0; q + 1 < hl && n < sizeof(args); q += 2) { args[n++] = (uint8_t)(hexv(hex[1 + q]) * 16 + hexv(hex[2 + q])); }
                }
                rc = node_local_call(&N, capid, method, args, n, res, sizeof(res), &rn);
            }
            printf("{\"event\":\"nodecall\",\"rc\":%d,\"result\":\"", rc);
            for (size_t q = 0; rc == 0 && q < rn; ++q) { printf("%02x", res[q]); }
            printf("\"}\n");
            run_steps();
        } else if (!strncmp(line, "shutdown ", 9)) {
            cmd_shutdown(line);
        } else if (!strcmp(line, "lat_take") || !strcmp(line, "lat_commit")) {
            if (line[4] == 'c') {
                ew_system_latency_commit(SYS);
            } else {
                static const char *const kinds[] = WEAVE_LATKIND_NAMES;
                static const char *const phases[] = WEAVE_LATPHASE_NAMES;
                node_lat_record rec;
                unsigned k, p, b, first = 1u;
                ew_system_latency_take(SYS, &rec);
                printf("{\"event\":\"lat\",\"entries\":[");
                for (k = 0; k < WEAVE_LATKIND__COUNT; ++k) {
                    for (p = 0; p < WEAVE_LATPHASE__COUNT; ++p) {
                        const node_lat_stat *st = &rec.stat[k][p];
                        unsigned total = 0u;
                        for (b = 0; b < WEAVE_LAT_BUCKETS; ++b) { total += st->hist[b]; }
                        if (total == 0u) { continue; }
                        printf("%s{\"kind\":\"%s\",\"phase\":\"%s\",\"hist\":[", first ? "" : ",", kinds[k], phases[p]);
                        for (b = 0; b < WEAVE_LAT_BUCKETS; ++b) { printf("%s%u", b ? "," : "", (unsigned)st->hist[b]); }
                        printf("],\"max\":%u}", (unsigned)st->max);
                        first = 0u;
                    }
                }
                printf("]}\n");
            }
        } else if (!strcmp(line, "info")) {
            ew_system_info inf;
            rt_stats st;
            uint8_t d[32];
            char sha[65];
            unsigned glow, ghard, gmax = 0u, gtouched;
            node_rect gnone = {0, 0, 0, 0};
            node_ghost_limits(&N, &glow, &ghard);
            node_ghost_summary(&N.ghost, &gnone, &gmax, &gtouched);
            ew_system_info_get(SYS, &inf);
            ew_system_rt_stats(SYS, &st);
            node_sha256_oneshot(FB, (size_t)EDGEWEAVE_BOARD.scene.width * (size_t)EDGEWEAVE_BOARD.scene.height, d);
            for (i = 0; i < 32; ++i) { snprintf(sha + 2 * i, 3, "%02x", d[i]); }
            printf("{\"event\":\"info\",\"fg_kind\":%d,\"fg_id\":", inf.fg_kind);
            jstr(inf.fg_id);
            printf(",\"notice\":");
            jstr(inf.notice);
            printf(",\"launches\":%u,\"failures\":%u,\"limit_hits\":%u,\"stash\":%d,\"full_refreshes\":%u,\"rescues\":%u,\"hub\":%d,"
                   "\"presents\":%d,\"full\":%d,\"partial\":%d,\"restarts\":%d,\"factory_calls\":%d,\"instr_last\":%llu,\"mem_peak\":%zu,\"mem_used\":%zu,\"fb_sha\":\"%s\","
                   "\"wait_ms\":%d,\"standby\":%d,\"notify_unread\":%u,\"passes\":%u,"
                   "\"standby_min\":%u,\"ghost_scale_pct\":%u,\"ghost_low\":%u,\"ghost_hard\":%u,\"ghost_max\":%u,\"kv_sets\":%d,\"sysset\":[%d,%d,%d,%d,%d],\"sync_mode\":%d,\"last_sync\":%lld,\"clock_paused\":%d,"
                   "\"lat_inputs\":%u,\"lat_partial\":%u,\"lat_full\":%u,\"lat_full_in_use\":%u,\"now_ms\":%u,\"keep_awake\":%d,\"busy\":%d,\"lock_ticks\":%u,\"title\":",
                   inf.launches, inf.failures, inf.rt_limit_hits, inf.stash, inf.full_refreshes, inf.rescues, inf.hub, presents, full_presents,
                   partial_presents, restarts, factory_calls, (unsigned long long)st.instr_last_turn, st.mem_peak, st.mem_used, sha, ew_system_wait_ms(SYS),
                   inf.standby, inf.notify_unread, inf.widget_passes,
                   ew_system_standby_min(SYS), ew_system_ghost_scale_pct(SYS), glow, ghard, gmax, kv_sets,
                   ew_system_setting(SYS, 0), ew_system_setting(SYS, 1), ew_system_setting(SYS, 2), ew_system_setting(SYS, 3), ew_system_setting(SYS, 4),
                   ew_system_sync_mode(SYS), (long long)inf.last_sync, inf.lock_clock_paused,
                   inf.lat_inputs, inf.lat_partial, inf.lat_full, inf.lat_full_in_use, g_now, ew_system_keep_awake(SYS), ew_system_busy(SYS), ew_system_lock_ticks(SYS));
            jstr(ew_system_device_title(SYS));
            printf("}\n");
        } else if (sscanf(line, "fb %63s", a) == 1) {
            FILE *fp = fopen(a, "wb");
            if (fp != NULL) {
                fwrite(FB, 1, (size_t)EDGEWEAVE_BOARD.scene.width * (size_t)EDGEWEAVE_BOARD.scene.height, fp);
                fclose(fp);
            }
            printf("{\"event\":\"fb\",\"path\":\"%s\"}\n", a);
        }
        flush_lines();
        printf("{\"event\":\"done\"}\n");
        fflush(stdout);
    }
    g_quit = 1;
    if (g_hub_port != 0) {
        if (g_fd >= 0) { shutdown(g_fd, SHUT_RDWR); }
        pthread_join(g_net_th, NULL);
    }
    free(line);
    return 0;
}
