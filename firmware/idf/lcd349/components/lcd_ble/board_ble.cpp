// BLE 承載（BorrowLink GATT，PROTOCOL.md §6）：NimBLE GATT server。
//
// 板子是 peripheral＋GATT server；host 跑 `weave ble-bridge` 當 central。
// service／characteristic UUID 見 PROTOCOL.md §6（註解裡同時留原文）。
// 一個 characteristic value 恰恰一個 BorrowLink frame（seq 2＋opcode 1＋payload）；
// channel 由 characteristic 決定（Control＝0、Reliable＝1），和 stream binding 的
// channel number 對齊。所以 node_core 完全不用改：這裡只是把 stream 位元組的
// channel＋len 包裝拆掉／加上（和 host 端 bridge 镜像的做法）。
//
// 安全：characteristic 要求加密（min_key_size 16）＋NimBLE bonding（JustWorks，
// No IO；金鑰存 NVS）。先用 bluetoothctl 配好對，之後重連自動加密。
// 未加密就來寫：回 INSUFFICIENT_AUTHENTICATION，central（BlueZ）會自己加密重試。
// Indicate 只在已加密的連線上送。
//
// 線程：NimBLE 跑自己的 task；回呼只做「收進佇列／記狀態」，實際收發都在
// node 那條 task（ble_send_stream／ble_recv_stream＋pump），共用狀態走 mutex。
// v1 只有 RELIABLE（Control＋Reliable Data）；Realtime characteristic 先不開。
#include "board_ble.hpp"

#include <cstring>

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "host/ble_att.h"
#include "host/ble_gap.h"
#include "host/ble_hs_adv.h"
#include "host/ble_gatt.h"
#include "host/ble_hs.h"
#include "host/ble_hs_mbuf.h"
#include "host/ble_sm.h"
#include "host/ble_store.h"

// ble_store_config_init 沒有公開標頭（範例也是這樣前向宣告的）：NVS 存 bond。
extern "C" void ble_store_config_init(void);
#include "host/ble_uuid.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"
#include "services/gap/ble_svc_gap.h"
#include "services/gatt/ble_svc_gatt.h"

namespace board {
namespace {

// PROTOCOL.md §6（canonical 字串寫在註解，底下是小端序位元組）：
static const ble_uuid128_t kSvcUuid =
    BLE_UUID128_INIT(0x1e, 0x09, 0x85, 0x17, 0x4e, 0xf2, 0xe2, 0xaa, 0xfa, 0x4d, 0x7d, 0x7f, 0xc8, 0xba, 0x67, 0x87);
static const ble_uuid128_t kCtrlUuid =
    BLE_UUID128_INIT(0xec, 0x71, 0x58, 0x8b, 0xd1, 0x1d, 0xbc, 0x90, 0x32, 0x49, 0xd2, 0x40, 0x1a, 0x68, 0x58, 0x25);
static const ble_uuid128_t kRelUuid =
    BLE_UUID128_INIT(0x19, 0x1b, 0x18, 0x9e, 0xa7, 0x6d, 0xf7, 0x8d, 0x47, 0x4d, 0xed, 0x36, 0x4e, 0xc1, 0x09, 0xb8);

constexpr const char *kTag = "ble";
constexpr uint16_t kNoConn = 0xffff;
constexpr size_t kMaxFrame = 512 + 16;  // ATT 上限 512 的餘裕；實際以連線 MTU 為準
constexpr int kQueueDepth = 8;

struct Frame {
  uint8_t channel;
  uint16_t len;
  uint8_t bytes[512 + 16];
};

uint16_t g_conn = kNoConn;
bool g_sub_ctrl = false;
bool g_sub_rel = false;
bool g_indicate_busy = false;
uint16_t g_ctrl_val = 0;
uint16_t g_rel_val = 0;

QueueHandle_t g_rx = nullptr;    // Frame（central 寫進來的）
QueueHandle_t g_tx = nullptr;    // Frame（要 indicate 出去的）
SemaphoreHandle_t g_lock = nullptr;

uint8_t g_staging[2048];         // net_send 進來的 stream 碎片暫存
size_t g_staging_len = 0;

// ---- 小工具（呼叫端自己保證有鎖，或只在單一 task 用） ---------------------

uint16_t handle_of(uint8_t channel) { return channel == 0 ? g_ctrl_val : g_rel_val; }

bool link_encrypted(uint16_t conn) {
  if (conn == kNoConn) {
    return false;
  }
  struct ble_gap_conn_desc desc;
  if (ble_gap_conn_find(conn, &desc) != 0) {
    return false;
  }
  return desc.sec_state.encrypted != 0;
}

bool link_encrypted_locked() { return link_encrypted(g_conn); }

void pump_tx_locked() {
  if (g_indicate_busy || g_conn == kNoConn) {
    return;
  }
  if (!g_sub_ctrl && !g_sub_rel) {
    return;
  }
  Frame f;
  if (xQueueReceive(g_tx, &f, 0) != pdTRUE) {
    return;
  }
  if (!link_encrypted_locked()) {
    ESP_LOGW(kTag, "link not encrypted, drop %u bytes", (unsigned)f.len);
    return;
  }
  struct os_mbuf *om = ble_hs_mbuf_from_flat(f.bytes, f.len);
  if (om == nullptr) {
    return;
  }
  int rc = ble_gatts_indicate_custom(g_conn, handle_of(f.channel), om);
  if (rc == 0) {
    g_indicate_busy = true;
  } else {
    ESP_LOGW(kTag, "indicate failed: %d", rc);
  }
}

// ---- NimBLE 回呼（跑在 NimBLE task） ---------------------------------------

int gap_event(struct ble_gap_event *event, void *) {
  switch (event->type) {
    case BLE_GAP_EVENT_CONNECT:
      if (event->connect.status == 0) {
        g_conn = event->connect.conn_handle;
        ESP_LOGI(kTag, "central connected");
      }
      return 0;
    case BLE_GAP_EVENT_DISCONNECT:
      g_conn = kNoConn;
      g_sub_ctrl = g_sub_rel = false;
      g_indicate_busy = false;
      g_staging_len = 0;
      xQueueReset(g_rx);
      xQueueReset(g_tx);
      ESP_LOGI(kTag, "disconnected, reason=%d", event->disconnect.reason);
      return 0;
    case BLE_GAP_EVENT_SUBSCRIBE:
      if (event->subscribe.attr_handle == g_ctrl_val) {
        g_sub_ctrl = event->subscribe.cur_indicate != 0;
      } else if (event->subscribe.attr_handle == g_rel_val) {
        g_sub_rel = event->subscribe.cur_indicate != 0;
      }
      return 0;
    case BLE_GAP_EVENT_NOTIFY_TX:
      g_indicate_busy = false;
      xSemaphoreTake(g_lock, portMAX_DELAY);
      pump_tx_locked();
      xSemaphoreGive(g_lock);
      return 0;
    default:
      return 0;
  }
}

int gatt_access(uint16_t conn_handle, uint16_t attr_handle, struct ble_gatt_access_ctxt *ctxt, void *arg) {
  (void)conn_handle;
  if (ctxt->op != BLE_GATT_ACCESS_OP_WRITE_CHR) {
    return BLE_ATT_ERR_UNLIKELY;
  }
  // 沒加密就拒收：central（BlueZ 有 bond）會自己加密重試。
  if (!link_encrypted(conn_handle)) {
    return BLE_ATT_ERR_INSUFFICIENT_AUTHEN;
  }
  uint8_t channel = static_cast<uint8_t>(reinterpret_cast<intptr_t>(arg));
  uint16_t total = OS_MBUF_PKTLEN(ctxt->om);
  if (total == 0 || total > sizeof(Frame::bytes)) {
    return BLE_ATT_ERR_INVALID_ATTR_VALUE_LEN;
  }
  Frame f = {};
  f.channel = channel;
  f.len = total;
  uint16_t got = 0;
  int rc = ble_hs_mbuf_to_flat(ctxt->om, f.bytes, sizeof(f.bytes), &got);
  if (rc != 0 || got != total) {
    return BLE_ATT_ERR_UNLIKELY;
  }
  if (xQueueSend(g_rx, &f, 0) != pdTRUE) {
    return BLE_ATT_ERR_INSUFFICIENT_RES;
  }
  return 0;
}

void advertise() {
  struct ble_hs_adv_fields fields = {};
  fields.flags = BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP;
  fields.uuids128 = const_cast<ble_uuid128_t *>(&kSvcUuid);
  fields.num_uuids128 = 1;
  fields.uuids128_is_complete = 1;
  fields.tx_pwr_lvl_is_present = 1;
  fields.tx_pwr_lvl = BLE_HS_ADV_TX_PWR_LVL_AUTO;
  // ADV_IND 可連線（central 看到 service UUID 會來連）；device name 放 scan response，省廣播位元組。
  int rc = ble_gap_adv_set_fields(&fields);
  struct ble_gap_adv_params adv_params = {};
  adv_params.conn_mode = BLE_GAP_CONN_MODE_UND;
  adv_params.disc_mode = BLE_GAP_DISC_MODE_GEN;
  adv_params.itvl_min = 0x20;
  adv_params.itvl_max = 0x40;
  rc = ble_gap_adv_start(BLE_OWN_ADDR_PUBLIC, nullptr, BLE_HS_FOREVER, &adv_params, gap_event, nullptr);
  if (rc != 0) {
    ESP_LOGE(kTag, "adv start: %d", rc);
  }
}

void on_sync() {
  uint8_t addr_type = 0;
  int rc = ble_hs_id_infer_auto(0, &addr_type);
  if (rc == 0) {
    advertise();
  } else {
    ESP_LOGE(kTag, "no ble address: %d", rc);
  }
}

// GATT 服務表（PROTOCOL.md §6）。val_handle 是輸出參數：add_svcs 時填入
// 上面宣告的 g_ctrl_val／g_rel_val，之後訂閱與 indicate 都靠它們認是哪個 characteristic。
const struct ble_gatt_chr_def gatt_svr_chrs[] = {
    {
        .uuid = reinterpret_cast<const ble_uuid_t *>(&kCtrlUuid),
        .access_cb = gatt_access,
        .arg = reinterpret_cast<void *>(0),
        // WRITE_NO_RSP 是給 BlueZ fd 式 IO 用的：它的 AcquireWrite 只認
        // write-without-response（見 BlueZ gatt-api 文件），沒有就 NotSupported。
        // 線上格式不變（Indicate＋Write 照契約），只是多一種寫法。
        .flags = BLE_GATT_CHR_F_INDICATE | BLE_GATT_CHR_F_WRITE | BLE_GATT_CHR_F_WRITE_NO_RSP,
        .min_key_size = 16,
        .val_handle = &g_ctrl_val,
    },
    {
        .uuid = reinterpret_cast<const ble_uuid_t *>(&kRelUuid),
        .access_cb = gatt_access,
        .arg = reinterpret_cast<void *>(1),
        .flags = BLE_GATT_CHR_F_INDICATE | BLE_GATT_CHR_F_WRITE | BLE_GATT_CHR_F_WRITE_NO_RSP,
        .min_key_size = 16,
        .val_handle = &g_rel_val,
    },
    {
        0, /* No more characteristics in this service. */
    },
};

const struct ble_gatt_svc_def gatt_svr_svcs[] = {
    {
        .type = BLE_GATT_SVC_TYPE_PRIMARY,
        .uuid = reinterpret_cast<const ble_uuid_t *>(&kSvcUuid),
        .characteristics = gatt_svr_chrs,
    },
    {
        0, /* No more services. */
    },
};

void on_reset(int reason) { ESP_LOGW(kTag, "nimble reset: %d", reason); }

void host_task(void *) {
  ESP_LOGI(kTag, "nimble host up");
  nimble_port_run();
  vTaskDelete(nullptr);
}

}  // namespace

bool ble_init() {
  static bool done = false;
  if (done) {
    return true;
  }
  g_rx = xQueueCreate(kQueueDepth, sizeof(Frame));
  g_tx = xQueueCreate(kQueueDepth, sizeof(Frame));
  g_lock = xSemaphoreCreateMutex();
  if (g_rx == nullptr || g_tx == nullptr || g_lock == nullptr) {
    return false;
  }
  if (nimble_port_init() != ESP_OK) {
    ESP_LOGE(kTag, "nimble_port_init failed");
    return false;
  }
  ble_hs_cfg.reset_cb = on_reset;
  ble_hs_cfg.sync_cb = on_sync;
  ble_hs_cfg.sm_io_cap = BLE_SM_IO_CAP_NO_IO;  // JustWorks；配對細節見 docs/ble-bridge.md
  ble_hs_cfg.sm_bonding = 1;
  ble_hs_cfg.sm_mitm = 0;
  ble_hs_cfg.sm_sc = 1;
  ble_hs_cfg.sm_our_key_dist = BLE_SM_PAIR_KEY_DIST_ENC;
  ble_hs_cfg.sm_their_key_dist = BLE_SM_PAIR_KEY_DIST_ENC;
  ble_hs_cfg.store_status_cb = ble_store_util_status_rr;
  ble_store_config_init();  // void：失敗會在 log 講，不擋開機
  ble_svc_gap_init();
  ble_svc_gatt_init();
  int rc = ble_gatts_count_cfg(gatt_svr_svcs);
  if (rc != 0) {
    ESP_LOGE(kTag, "gatts count: %d", rc);
    return false;
  }
  rc = ble_gatts_add_svcs(gatt_svr_svcs);
  if (rc != 0) {
    ESP_LOGE(kTag, "gatts add: %d", rc);
    return false;
  }
  rc = ble_svc_gap_device_name_set("EDGEWEAVE-349");
  if (rc != 0) {
    ESP_LOGE(kTag, "gap name: %d", rc);
    return false;
  }
  done = true;
  nimble_port_freertos_init(host_task);
  return true;
}

// ---- 對 node 平台層的介面（跑在 node task） --------------------------------

bool ble_wait_link(int timeout_ms) {
  int waited = 0;
  while (waited < timeout_ms) {
    xSemaphoreTake(g_lock, portMAX_DELAY);
    bool ok = g_conn != kNoConn && g_sub_ctrl && g_sub_rel;
    xSemaphoreGive(g_lock);
    if (ok) {
      return true;
    }
    vTaskDelay(pdMS_TO_TICKS(50));
    waited += 50;
  }
  return false;
}

int ble_send_stream(const uint8_t *bytes, size_t n) {
  // stream 碎片在這裡組回完整 frame（channel 1 byte＋len 2 bytes big-endian＋內容）。
  if (g_staging_len + n > sizeof(g_staging)) {
    g_staging_len = 0;  // 塞不下就丟掉重來（不該發生：Hub 照 max_rx 切）。
    return -1;
  }
  memcpy(g_staging + g_staging_len, bytes, n);
  g_staging_len += n;
  xSemaphoreTake(g_lock, portMAX_DELAY);
  while (g_staging_len >= 3) {
    uint8_t channel = g_staging[0];
    size_t flen = (static_cast<size_t>(g_staging[1]) << 8) | g_staging[2];
    if (flen > sizeof(Frame::bytes)) {
      g_staging_len = 0;
      xSemaphoreGive(g_lock);
      return -1;
    }
    if (g_staging_len < 3u + flen) {
      break;  // 還沒收齊，等下一批
    }
    if (channel > 1) {
      g_staging_len = 0;  // v1 只有 Control(0)／Reliable(1)
      xSemaphoreGive(g_lock);
      return -1;
    }
    Frame f = {};
    f.channel = channel;
    f.len = static_cast<uint16_t>(flen);
    memcpy(f.bytes, g_staging + 3, flen);
    memmove(g_staging, g_staging + 3 + flen, g_staging_len - 3 - flen);
    g_staging_len -= 3 + flen;
    // 塞車就等一下再塞（放開 mutex 讓 NimBLE 的確認回來清出空間，最多等 2 秒）。
    // 真的塞爆才回 -1（呼叫端當作傳輸錯誤，核心會 RESET／重試）。
    int waited_ms = 0;
    while (xQueueSend(g_tx, &f, 0) != pdTRUE) {
      xSemaphoreGive(g_lock);
      if (waited_ms >= 2000) {
        return -1;
      }
      vTaskDelay(pdMS_TO_TICKS(20));
      waited_ms += 20;
      xSemaphoreTake(g_lock, portMAX_DELAY);
      if (g_conn == kNoConn) {
        xSemaphoreGive(g_lock);
        return -1;
      }
    }
  }
  pump_tx_locked();
  xSemaphoreGive(g_lock);
  return 0;
}

int ble_recv_stream(uint8_t *buf, size_t cap, int timeout_ms) {
  // 收一或多個完整 frame（每個都帶 channel＋len）。0＝逾時，<0＝斷線。
  Frame f;
  size_t off = 0;
  int waited = 0;
  for (;;) {
    if (g_conn == kNoConn) {
      return -1;
    }
    if (xQueueReceive(g_rx, &f, 0) == pdTRUE) {
      size_t need = 3u + f.len;
      if (off + need > cap) {
        // 這一批放不下：先交出去，剩下的下次再拿（frame 本身是完整的）。
        break;
      }
      buf[off] = f.channel;
      buf[off + 1] = static_cast<uint8_t>(f.len >> 8);
      buf[off + 2] = static_cast<uint8_t>(f.len & 0xff);
      memcpy(buf + off + 3, f.bytes, f.len);
      off += need;
      if (off > 0) {
        break;  // 一次交一批，剩下的下次
      }
    }
    if (off > 0) {
      break;
    }
    if (timeout_ms >= 0 && waited >= timeout_ms) {
      return 0;
    }
    vTaskDelay(pdMS_TO_TICKS(20));
    waited += 20;
    xSemaphoreTake(g_lock, portMAX_DELAY);
    pump_tx_locked();  // 讀的空檔也推一把發送（單 task 兩邊都要動）
    xSemaphoreGive(g_lock);
  }
  return static_cast<int>(off);
}

bool ble_connected() { return g_conn != kNoConn; }

void ble_shutdown() {
  ble_gap_adv_stop();
}

void ble_ensure_adv() {
  // 已在廣播就別重開（重開會報錯洗版）；停了才開，讓 bridge 隨時連得上。
  if (!ble_gap_adv_active()) {
    advertise();
  }
}

void ble_reset_stream() {
  xSemaphoreTake(g_lock, portMAX_DELAY);
  g_staging_len = 0;
  xSemaphoreGive(g_lock);
}

uint16_t ble_max_frame() {
  if (g_conn == kNoConn) {
    return 0;
  }
  uint16_t mtu = ble_att_mtu(g_conn);
  if (mtu < 3u + 3u + 14u) {  // ATT 頭＋frame 頭＋契約最小 payload
    return 0;
  }
  uint16_t cap = mtu - 6;
  return cap > 512 ? 512 : cap;
}

}  // namespace board
