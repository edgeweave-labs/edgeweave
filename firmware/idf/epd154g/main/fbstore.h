#pragma once
/* 面板內容的持久儲存：fbstore 分區裡 5 個輪流寫的槽（平均磨損）。每槽 = 標頭（magic、序號、長度、CRC）＋資料。 */
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif
/* 回傳長度、沒有有效資料或太大回 -1 */
int fbstore_get(void *buf, size_t cap);
/* 0 成功 */
int fbstore_put(const void *buf, size_t len);
#ifdef __cplusplus
}
#endif
