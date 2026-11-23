// 共用 I2C 匯流排（I2C0，SDA=41／SCL=42）。沿用原廠 metalio_i2c_bus.cc 的建法（建立前 bit-bang 9 個時脈＋STOP 解開粘住的 SDA；內部上拉、glitch 7），
// 但失敗不 abort（原廠是 ESP_ERROR_CHECK），並提供連續失敗後的匯流排恢復。
#pragma once

#include "driver/i2c_master.h"
#include "esp_err.h"

namespace board {

// 建立（或重建）匯流排。成功回 true；失敗（驅動回錯誤）回 false，bus 為 nullptr。重建會讓舊的 device 句柄失效，呼叫端要重新 add。
bool i2c_open();
i2c_master_bus_handle_t i2c_bus();

// 每次 I2C 操作之後把結果報進來：成功清掉連續失敗計數；連續失敗 kI2cRecoverAfter 次就呼叫 i2c_master_bus_reset 恢復匯流排
// （至少隔 kI2cRecoverGapMs 才做一次，免得出事時每一個失敗都重設）。回傳原本的 err，方便 `return i2c_note(e)`。
esp_err_t i2c_note(esp_err_t err);

// 之後的執行期 I2C 一律走這三個函式（開機時的 probe、讀 ID 例外）：它們在整條匯流排的「閘門」之內做事，
// light sleep 前 i2c_quiesce 拿住閘門就保證沒有交易做到一半（睡眠會把 I2C 週邊停在半途，可能讓從機拉住 SDA）。timeout_ms 是 I2C 逾時，等閘門另有上限（timeout_ms＋kGateExtraMs）。
esp_err_t i2c_tx(i2c_master_dev_handle_t dev, const uint8_t *w, size_t wl, int timeout_ms);
esp_err_t i2c_txrx(i2c_master_dev_handle_t dev, const uint8_t *w, size_t wl, uint8_t *r, size_t rl, int timeout_ms);
esp_err_t i2c_probe_gated(i2c_master_bus_handle_t bus, uint8_t addr, int timeout_ms);
// 拿住閘門（等最多 timeout_ms）：回 true 才算拿到，之後一定要 i2c_resume。
bool i2c_quiesce(int timeout_ms);
void i2c_resume();

// 到目前為止恢復過幾次（診斷用，印在開機後的 log）。
unsigned i2c_recoveries();

}  // namespace board
