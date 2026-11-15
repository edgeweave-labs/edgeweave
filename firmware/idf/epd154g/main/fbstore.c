#include "fbstore.h"

#include <string.h>

#include "esp_log.h"
#include "esp_partition.h"
#include "esp_rom_crc.h"

#define SLOT_BYTES 0x3000u /* 3 個 4KB 磁區：放得下 200×200×2bpp ＝ 10000 bytes ＋ 標頭 */
#define SLOTS 5u
#define MAGIC 0x45574642u /* "EWFB" */

typedef struct {
    uint32_t magic;
    uint32_t seq;
    uint32_t len;
    uint32_t crc;
} slot_head;

static const esp_partition_t *part(void)
{
    static const esp_partition_t *p;
    if (p == NULL) {
        p = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, (esp_partition_subtype_t)0x40, "fbstore");
    }
    return p;
}

/* 找序號最大的有效槽；回傳槽號或 -1，並回傳它的序號與標頭 */
static int newest(const esp_partition_t *p, uint32_t *seq_out, slot_head *head_out, uint32_t *next_free)
{
    int best = -1;
    uint32_t best_seq = 0, i;
    static uint8_t tmp[SLOT_BYTES];

    *next_free = 0;
    for (i = 0; i < SLOTS; ++i) {
        slot_head h;
        if (esp_partition_read(p, i * SLOT_BYTES, &h, sizeof(h)) != ESP_OK || h.magic != MAGIC ||
            h.len > SLOT_BYTES - sizeof(h)) {
            continue;
        }
        if (esp_partition_read(p, i * SLOT_BYTES + sizeof(h), tmp, h.len) != ESP_OK ||
            esp_rom_crc32_le(0, tmp, h.len) != h.crc) {
            continue;
        }
        if (best < 0 || (int32_t)(h.seq - best_seq) > 0) {
            best = (int)i;
            best_seq = h.seq;
            *head_out = h;
        }
    }
    *seq_out = best_seq;
    *next_free = best < 0 ? 0u : ((uint32_t)best + 1u) % SLOTS;
    return best;
}

int fbstore_get(void *buf, size_t cap)
{
    const esp_partition_t *p = part();
    slot_head h;
    uint32_t seq, nx;
    int slot;

    if (p == NULL) {
        return -1;
    }
    slot = newest(p, &seq, &h, &nx);
    if (slot < 0 || h.len > cap) {
        return -1;
    }
    if (esp_partition_read(p, (uint32_t)slot * SLOT_BYTES + sizeof(h), buf, h.len) != ESP_OK) {
        return -1;
    }
    return (int)h.len;
}

int fbstore_put(const void *buf, size_t len)
{
    const esp_partition_t *p = part();
    slot_head h, old;
    uint32_t seq, slot;

    if (p == NULL || len > SLOT_BYTES - sizeof(h)) {
        return -1;
    }
    (void)newest(p, &seq, &old, &slot);
    h.magic = 0xffffffffu;               /* 標頭最後才寫：寫到一半斷電，這個槽不會被當成有效 */
    h.seq = seq + 1u;
    h.len = (uint32_t)len;
    h.crc = esp_rom_crc32_le(0, (const uint8_t *)buf, len);
    if (esp_partition_erase_range(p, slot * SLOT_BYTES, SLOT_BYTES) != ESP_OK ||
        esp_partition_write(p, slot * SLOT_BYTES + sizeof(h), buf, len) != ESP_OK) {
        return -1;
    }
    h.magic = MAGIC;
    return esp_partition_write(p, slot * SLOT_BYTES, &h, sizeof(h)) == ESP_OK ? 0 : -1;
}
