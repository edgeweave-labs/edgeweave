#define _POSIX_C_SOURCE 200809L
/*
 * node-clock-test：node_core 的 sys.clock.now（經本機入口 node_local_call），用 Metalio 的板子描述（宣告了 sys.clock）。
 * 用法：node-clock-test fixed|none|fail|nohook
 *   fixed   平台回一個固定時間（2026-11-24 03:04:05 UTC+8、source rtc）
 *   none    平台回 source＝NULL、數字全 0（還沒有可信的時間）
 *   fail    平台的 clock_now 回 -1
 *   nohook  沒有登記 clock_now
 * 印一行 JSON：{"rc":…,"result":"<回覆 CBOR 的十六進位>"}，給 tests/test_metalio_power.py 解碼。
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "node_core.h"

#include BOARD_HEADER

static int mode;

static int p_connect(void *c) { (void)c; return -1; }
static int p_send(void *c, const uint8_t *b, size_t n) { (void)c; (void)b; (void)n; return -1; }
static int p_recv(void *c, uint8_t *b, size_t cap, int t) { (void)c; (void)b; (void)cap; (void)t; return -1; }
static void p_close(void *c) { (void)c; }
static uint32_t p_now(void *c) { (void)c; return 0u; }
static int p_random(void *c, void *b, size_t n) { (void)c; memset(b, 0xa5, n); return 0; }
static int p_present(void *c, const uint8_t *fb, int w, int h) { (void)c; (void)fb; (void)w; (void)h; return 0; }
static int p_get(void *c, const char *k, void *b, size_t cap) { (void)c; (void)k; (void)b; (void)cap; return -1; }
static int p_put(void *c, const char *k, const void *b, size_t n) { (void)c; (void)k; (void)b; (void)n; return 0; }
static int p_wake(void *c) { (void)c; return NODE_WAKE_FIRST_BOOT; }
static void p_sleep(void *c, uint32_t s) { (void)c; (void)s; }

static int p_clock(void *c, node_clock *out)
{
    (void)c;
    if (mode == 2) { return -1; }
    if (mode == 1) { return 0; }   /* 已清成 0、source＝NULL */
    out->epoch = 1795460645;        /* 2026-11-24 03:04:05 +08:00＝2026-11-23 19:04:05 UTC */
    out->tz_offset_min = 480;
    out->y = 2026; out->mo = 11; out->d = 24; out->h = 3; out->mi = 4; out->s = 5; out->wday = 2;
    out->source = "rtc";
    return 0;
}

int main(int argc, char **argv)
{
    node_config cfg;
    node_platform plat;
    static node N;
    size_t fb_bytes = node_fb_needed(&EDGEWEAVE_BOARD), olen = 0u, i;
    uint8_t *fb = (uint8_t *)calloc(1, fb_bytes);
    static uint8_t out[4096];
    static const uint8_t no_args[] = {0xa0};
    int rc;

    if (argc != 2 || fb == NULL) { return 2; }
    mode = strcmp(argv[1], "none") == 0 ? 1 : strcmp(argv[1], "fail") == 0 ? 2 : 0;
    node_config_defaults(&cfg);
    cfg.board = &EDGEWEAVE_BOARD;
    cfg.name = "clock-test";
    cfg.token = "";
    cfg.awake_forever = 1;
    memset(&plat, 0, sizeof(plat));
    plat.net_connect = p_connect; plat.net_send = p_send; plat.net_recv = p_recv; plat.net_close = p_close;
    plat.now_ms = p_now; plat.random = p_random; plat.display_present = p_present;
    plat.store_get = p_get; plat.store_put = p_put; plat.wake_reason = p_wake; plat.deep_sleep = p_sleep;
    if (strcmp(argv[1], "nohook") != 0) { plat.clock_now = p_clock; }
    if (node_init(&N, &cfg, &plat, fb, fb_bytes) != 0) { return 3; }
    rc = node_local_call(&N, "clock", "now", no_args, sizeof(no_args), out, sizeof(out), &olen);
    printf("{\"rc\":%d,\"result\":\"", rc);
    for (i = 0; i < olen; ++i) { printf("%02x", out[i]); }
    printf("\"}\n");
    return 0;
}
