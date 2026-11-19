#pragma once
// BLE 承載（BorrowLink GATT，PROTOCOL.md §6）：NimBLE GATT server。
//
// 板子是 peripheral＋GATT server；host 跑 `weave ble-bridge` 當 central＋GATT client。
// 一個 characteristic value 恰恰一個 BorrowLink frame（seq 2＋opcode 1＋payload）；
// channel 由 characteristic 決定（Control=0、Reliable=1），和 stream binding 的
// channel number 對齊。RELIABLE only（v1）；Realtime characteristic 先不開。
//
// 線格式和 Hub 那邊的 stream binding（channel＋len＋frame）只差一層包裝：
//   送出：stream bytes 拆成幀（channel＋len 在這裡剝掉），一幀一次 indicate。
//   收到：一次 Write 就是一幀，補上 channel＋len 交回去（node_core 完全不用改）。
// 所以 node_core 照樣跑它的 stream＋session＋Message，只是底下的位元組走 BLE。
//
// 喚醒與睡眠：廣播從開機就開；central 連上＋訂閱後 p_net_connect 才放行。
// 深睡照舊（重開機，回來重廣播；bond 存在 NVS，central 直接加密重連）。
// 有線待命那套（USB）照舊，和 BLE 不衝突。
#include <cstddef>
#include <cstdint>

namespace board {

// NimBLE 初始化＋GATT＋開始廣播（重複呼叫無害）。回 false 就沒 BLE 可用。
bool ble_init();

// 等 central 連上並訂閱 Control＋Reliable（秒級超時）。成了回 true。
bool ble_wait_link(int timeout_ms);

// stream 位元組餵進來（任意切分都行，這裡自己照 channel＋len 拆幀）。
// 每幀一次 indicate（一次只能飛一個，裡面排隊）。0 成功。
int ble_send_stream(const uint8_t *bytes, size_t n);

// 拿收到的位元組（已經補好 channel＋len，一或多幀）。
// >0 位元組數、0＝逾時、<0＝斷線（link lost）。
int ble_recv_stream(uint8_t *buf, size_t cap, int timeout_ms);

// GATT 還連著（不管有沒有訂閱；訂閱狀態另外看）。
bool ble_connected();

// 連著而且 Control＋Reliable 都訂閱了（= bridge 準備好轉框；ble_wait_link 等的就是這個）。
bool ble_link_ready();

// 第幾條 link（每次 central 連上加一）。待命時比對「這輪用的那條」和現在這條是不是同一條。
uint32_t ble_link_gen();

// 停廣播（要換 WiFi／要睡之前）：不斷已有的連線，只是不再接受新的；斷線後也不再自動重開。
// ble_ensure_adv：開廣播，之後斷線會自動重開（直到 ble_shutdown）。
void ble_shutdown();
void ble_ensure_adv();

// session 結束：丟掉半包，下個 session 從乾淨的 stream 開始。
void ble_reset_stream();

// 接收佇列滿了而拒收的 frame 累計（0＝從沒溢位）。
uint32_t ble_rx_lost();

// 新 session 開始前清掉上一個 session 的殘餘 frame：丟到連續 quiet_ms 沒有新 frame，最多等 max_ms。回傳丟掉幾個。
int ble_flush_stale(int quiet_ms, int max_ms);

// 目前連線的 ATT_MTU - 6（session 宣告 max_rx 用；沒連線回 0）。
uint16_t ble_max_frame();

}  // namespace board
