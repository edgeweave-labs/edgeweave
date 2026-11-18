#pragma once
// 開機 I2C 掃描結果的一行格式（純函式，沒有 IDF 依賴；tests/test_touch_diag.py 用 gcc 編來驗）。
// 範例：`i2c scan sda=17 scl=18: 0x20 0x3b`；沒有任何裝置：`i2c scan sda=17 scl=18: (none)`；
// 匯流排卡住（探測逾時，不是 NACK）：`i2c scan sda=17 scl=18: (none) bus stuck: 112 probes timed out`。
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#ifdef __cplusplus
extern "C" {
#endif

/* addrs：有 ACK 的 7 位元位址（由小到大）；timeouts：探測逾時的次數（0＝正常）。回寫入的字元數（不含結尾）。 */
static inline int ew_i2c_scan_line(char *out, size_t cap, int sda, int scl, const uint8_t *addrs, int count,
                                   int timeouts)
{
    if (cap == 0) {
        return 0;
    }
    int n = snprintf(out, cap, "i2c scan sda=%d scl=%d:", sda, scl);
    if (count == 0 && n > 0 && (size_t)n < cap) {
        n += snprintf(out + n, cap - (size_t)n, " (none)");
    }
    for (int i = 0; i < count && n > 0 && (size_t)n < cap; ++i) {
        n += snprintf(out + n, cap - (size_t)n, " 0x%02x", addrs[i]);
    }
    if (timeouts > 0 && n > 0 && (size_t)n < cap) {
        n += snprintf(out + n, cap - (size_t)n, " bus stuck: %d probes timed out", timeouts);
    }
    if (n < 0) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)n < cap ? n : (int)cap - 1;
}

#ifdef __cplusplus
}
#endif
