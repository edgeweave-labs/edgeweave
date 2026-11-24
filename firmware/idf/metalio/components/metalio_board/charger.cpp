// 部分程式改寫自 CloudZao/Metalio-E-INK4@d12f481（Copyright (c) 2026 CloudZao，MIT；授權全文見 LICENSE-CloudZao，來源與差異見 SOURCE.md）。
// CX25601N 充電 IC。出處：CloudZao/Metalio-E-INK4@d12f481 main/boards/common/power/cx25601n.cc（MIT；暫存器對照 MediaTek 參考驅動 cx2560x.c）。
// 保留的：暫存器位址與位元、hw_init_defaults 的序列（含廠商私有暫存器 0x70 解鎖與 0x86／0x3A／0x46）、VREG 固定 4400 mV 的維護任務
// （低於截止電壓關 EN_TERM、已終止且電流≈0 且電壓低於截止就 kick 再充、無輸入且電壓 ≤3100 mV 時 BATFET shutdown）。
// 去掉的：OTG、浅睡掛起、PowerPolicy 的 lp_probe。
#include "charger.hpp"

#include "board_i2c.hpp"
#include "board_power.hpp"
#include "esp_check.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "metalio_logic.h"
#include "metalio_pins.h"

namespace board {
namespace {

constexpr const char *kTag = "cx25601n";

constexpr uint8_t REG_ICHG_LO = 0x02;
constexpr uint8_t REG_ICHG_HI = 0x03;
constexpr uint8_t REG_VREG_LO = 0x04;
constexpr uint8_t REG_VREG_HI = 0x05;
constexpr uint8_t REG_IINDPM_LO = 0x06;
constexpr uint8_t REG_IINDPM_HI = 0x07;
constexpr uint8_t REG_IPRECHG_LO = 0x10;
constexpr uint8_t REG_IPRECHG_HI = 0x11;
constexpr uint8_t REG_ITERM_LO = 0x12;
constexpr uint8_t REG_ITERM_HI = 0x13;
constexpr uint8_t REG_CHG_CTRL0 = 0x14;
constexpr uint8_t REG_CHG_TMR = 0x15;
constexpr uint8_t REG_CHG_CTRL1 = 0x16;  // EN_HIZ bit4、EN_CHG bit5、WDT[1:0]
constexpr uint8_t REG_CHG_CTRL3 = 0x18;  // BATFET_DLY bit2
constexpr uint8_t REG_PART_INFO = 0x38;
constexpr uint8_t REG_STATUS1 = 0x1E;
constexpr uint8_t REG_UNLOCK = 0x70;

constexpr int kI2cTimeoutMs = 100;                // 原廠 I2C_TIMEOUT_MS
constexpr uint32_t kSpeedHz = 400000;             // 原廠：Fast Mode
constexpr int32_t kUvBatfetShutdownMv = 3100;     // 原廠 kUvBatfetShutdownMv
constexpr uint32_t kVregMv = 4400;                // 原廠默認 VREG
constexpr uint32_t kVregMin = 3840, kVregMax = 4800, kVregStep = 10;
constexpr uint32_t kIchgMin = 80, kIchgMax = 3040, kIchgStep = 80;
constexpr uint32_t kIindpmMin = 100, kIindpmMax = 3000, kIindpmStep = 20;

i2c_master_dev_handle_t g_dev = nullptr;
SemaphoreHandle_t g_lock = nullptr;
bool g_ready = false;
uint32_t g_vreg_now_mv = 0;
bool g_uv_done = false;
volatile bool g_paused = false;   // light sleep 期間維護任務不做事

esp_err_t read_byte(uint8_t reg, uint8_t *val) { return i2c_note(i2c_txrx(g_dev, &reg, 1, val, 1, kI2cTimeoutMs)); }

esp_err_t write_byte(uint8_t reg, uint8_t val) {
  const uint8_t buf[2] = {reg, val};
  return i2c_note(i2c_tx(g_dev, buf, 2, kI2cTimeoutMs));
}

esp_err_t update_bits(uint8_t reg, uint8_t mask, uint8_t shift, uint8_t field) {
  uint8_t cur = 0;
  esp_err_t err = read_byte(reg, &cur);
  if (err != ESP_OK) {
    return err;
  }
  const uint8_t m = static_cast<uint8_t>(mask << shift);
  cur = static_cast<uint8_t>((cur & static_cast<uint8_t>(~m)) | ((field << shift) & m));
  return write_byte(reg, cur);
}

esp_err_t read_bits(uint8_t reg, uint8_t mask, uint8_t shift, uint8_t *field) {
  uint8_t cur = 0;
  esp_err_t err = read_byte(reg, &cur);
  if (err != ESP_OK) {
    return err;
  }
  *field = static_cast<uint8_t>((cur >> shift) & mask);
  return ESP_OK;
}

esp_err_t set_vreg_hw_mv(uint32_t mv) {
  if (mv < kVregMin) mv = kVregMin;
  if (mv > kVregMax) mv = kVregMax;
  const uint32_t code = mv / kVregStep;
  xSemaphoreTake(g_lock, portMAX_DELAY);
  esp_err_t err = update_bits(REG_VREG_LO, 0x1F, 3, static_cast<uint8_t>(code & 0x1F));
  if (err == ESP_OK) {
    err = update_bits(REG_VREG_HI, 0x0F, 0, static_cast<uint8_t>((code >> 5) & 0x0F));
  }
  xSemaphoreGive(g_lock);
  return err;
}

void apply_vreg_fixed(uint32_t mv) {
  if (mv < kVregMin) mv = kVregMin;
  if (mv > kVregMax) mv = kVregMax;
  if (mv == g_vreg_now_mv) {
    return;
  }
  if (set_vreg_hw_mv(mv) == ESP_OK) {
    g_vreg_now_mv = mv;
  }
}

void set_en_term(bool enable) {
  update_bits(REG_CHG_CTRL0, 0x01, 2, enable ? 1 : 0);  // EN_TERM @ REG0x14 bit2（廠商 cx2560x.c）
}

esp_err_t get_chrg_stat(uint8_t *stat) {
  xSemaphoreTake(g_lock, portMAX_DELAY);
  const esp_err_t err = read_bits(REG_STATUS1, 0x03, 3, stat);
  xSemaphoreGive(g_lock);
  return err;
}

esp_err_t get_vbus_stat(uint8_t *stat) {
  xSemaphoreTake(g_lock, portMAX_DELAY);
  const esp_err_t err = read_bits(REG_STATUS1, 0x07, 0, stat);
  xSemaphoreGive(g_lock);
  return err;
}

// 低於截止電壓且已終止時：關 EN_TERM、toggle EN_CHG 再開一輪（原廠 kick_recharge）
void kick_recharge(int32_t vbat, uint32_t vreg_target) {
  ESP_LOGI(kTag, "recharge kick: vbat=%ldmV < VREG=%lumV", static_cast<long>(vbat), static_cast<unsigned long>(vreg_target));
  apply_vreg_fixed(vreg_target);
  xSemaphoreTake(g_lock, portMAX_DELAY);
  set_en_term(false);
  update_bits(REG_CHG_CTRL1, 0x01, 5, 0);  // EN_CHG off
  update_bits(REG_CHG_CTRL1, 0x01, 4, 0);  // clear HIZ
  xSemaphoreGive(g_lock);
  vTaskDelay(pdMS_TO_TICKS(200));
  xSemaphoreTake(g_lock, portMAX_DELAY);
  update_bits(REG_CHG_CTRL1, 0x01, 4, 0);
  update_bits(REG_CHG_CTRL1, 0x01, 5, 1);  // EN_CHG on
  xSemaphoreGive(g_lock);
  vTaskDelay(pdMS_TO_TICKS(500));
  uint8_t stat = 0;
  const bool ok = (get_chrg_stat(&stat) == ESP_OK);
  ESP_LOGI(kTag, "recharge after: stat=%u%s", static_cast<unsigned>(stat), ok ? "" : " (read failed)");
}

uint32_t now_ms() { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

// 固定 VREG；只負責 EN_TERM 與低於截止時的再充 kick，另有欠壓保護（原廠 charger_vreg_task）。
// 和原廠不同（SOURCE.md 偏差 45）：kick 只在 VBUS 有輸入時做，kick 之後仍沒開始充電會退避；沒有 kick 要做就用 10 秒週期
void vreg_task(void *) {
  ml_recharge rc;
  ml_recharge_init(&rc);
  for (;;) {
    const uint32_t vreg_target = kVregMv;
    const int32_t vbat_peek = static_cast<int32_t>(battery_millivolts());
    const bool below_cutoff = (vbat_peek >= 2500 && static_cast<uint32_t>(vbat_peek) < vreg_target);
    uint32_t wait_ms = ML_RECHARGE_IDLE_MS;
    if (!g_paused && below_cutoff) {
      uint8_t pv = 0, ps = 0;
      const bool pv_ok = (get_vbus_stat(&pv) == ESP_OK);
      const bool ps_ok = (get_chrg_stat(&ps) == ESP_OK);
      if (pv_ok && ps_ok) {
        wait_ms = ml_recharge_next_ms(&rc, pv != 0, ps, true, now_ms());
      }
    }
    vTaskDelay(pdMS_TO_TICKS(wait_ms));
    if (g_paused) {
      continue;   // 剛要睡或剛醒：這一輪不做（原廠是把整個任務 suspend）
    }

    apply_vreg_fixed(vreg_target);

    const int32_t vbat = static_cast<int32_t>(battery_millivolts());
    int16_t ma = 0;
    battery_current_ma(&ma);
    const int32_t ima = ma > 0 ? ma : 0;
    uint8_t stat = 0;
    const bool have_stat = (get_chrg_stat(&stat) == ESP_OK);
    const bool vbat_below = (vbat >= 2500 && static_cast<uint32_t>(vbat) < vreg_target);

    // 欠壓保護：無輸入且 VBAT≤3.1V → 寫 0x18=0x01 關 BATFET
    if (!g_uv_done && vbat >= 2500 && vbat <= kUvBatfetShutdownMv) {
      uint8_t vbus = 0;
      if (get_vbus_stat(&vbus) == ESP_OK && vbus == 0) {
        ESP_LOGW(kTag, "UV protect: vbat=%ldmV -> REG0x18=0x01 (BATFET shutdown)", static_cast<long>(vbat));
        xSemaphoreTake(g_lock, portMAX_DELAY);
        const esp_err_t err = write_byte(REG_CHG_CTRL3, 0x01);  // 整寄存器寫 0x01：BATFET_CTRL=01 Shutdown，BATFET_DLY=0
        xSemaphoreGive(g_lock);
        if (err == ESP_OK) {
          g_uv_done = true;
        }
      }
    } else if (g_uv_done && vbat > kUvBatfetShutdownMv + 100) {
      g_uv_done = false;  // 電壓回升後允許再次武裝
    }

    // 未到截止：關 EN_TERM；到了才允許按 ITERM 停充
    xSemaphoreTake(g_lock, portMAX_DELAY);
    set_en_term(!vbat_below);
    xSemaphoreGive(g_lock);

    uint8_t vbus_now = 0;
    const bool have_vbus = (get_vbus_stat(&vbus_now) == ESP_OK);
    // 讀不到輸入或充電狀態＝不 kick（stat 給 0xFF：當成「不是 NOT_CHARGING」）
    if (ml_recharge_step(&rc, have_vbus && vbus_now != 0, have_stat ? stat : 0xFFu, static_cast<int>(ima), vbat_below, now_ms())) {
      kick_recharge(vbat, vreg_target);
    }
  }
}

void unlock_private(bool enable) {
  if (!enable) {
    write_byte(REG_UNLOCK, 0x00);
    return;
  }
  for (int i = 0; i < 10; i++) {
    write_byte(REG_UNLOCK, 0x00);
    write_byte(REG_UNLOCK, 0x50);
    write_byte(REG_UNLOCK, 0x57);
    write_byte(REG_UNLOCK, 0x44);
    uint8_t v = 0;
    if (read_byte(REG_UNLOCK, &v) == ESP_OK && v == 0x03) {
      return;
    }
  }
  ESP_LOGW(kTag, "private register unlock failed");
}

esp_err_t set_iindpm_nolock(uint32_t ma) {
  if (ma < kIindpmMin) ma = kIindpmMin;
  if (ma > kIindpmMax) ma = kIindpmMax;
  uint32_t code = ma / kIindpmStep;
  if (code < 5) code = 5;
  if (code > 150) code = 150;
  // IINDPM[3:0] @ 0x06[7:4]、IINDPM[7:4] @ 0x07[3:0]
  esp_err_t err = update_bits(REG_IINDPM_LO, 0x0F, 4, static_cast<uint8_t>(code & 0x0F));
  if (err == ESP_OK) {
    err = update_bits(REG_IINDPM_HI, 0x0F, 0, static_cast<uint8_t>((code >> 4) & 0x0F));
  }
  return err;
}

esp_err_t set_ichg(uint32_t ma) {
  if (ma < kIchgMin) ma = kIchgMin;
  if (ma > kIchgMax) ma = kIchgMax;
  uint32_t code = ma / kIchgStep;
  if (code < 1) code = 1;
  if (code > 38) code = 38;
  const uint32_t applied = code * kIchgStep;
  xSemaphoreTake(g_lock, portMAX_DELAY);
  // ICHG[1:0] @ 0x02[7:6]、ICHG[5:2] @ 0x03[3:0]
  esp_err_t err = update_bits(REG_ICHG_LO, 0x03, 6, static_cast<uint8_t>(code & 0x03));
  if (err == ESP_OK) {
    err = update_bits(REG_ICHG_HI, 0x0F, 0, static_cast<uint8_t>((code >> 2) & 0x0F));
  }
  if (err == ESP_OK) {
    err = set_iindpm_nolock(applied);  // 寫 ICHG 時同步寫輸入限流，避免被 SDP 等預設限流卡住
  }
  xSemaphoreGive(g_lock);
  return err;
}

esp_err_t hw_init_defaults(uint32_t ichg_ma) {
  // 上電關閉 D+/D- 自動識別，避免被判定為 SDP 後限流 500 mA（REG0x15 bit6 EN_AUTO_INDET：關＝0）
  ESP_RETURN_ON_ERROR(update_bits(REG_CHG_TMR, 0x01, 6, 0), kTag, "dis_dpdm");
  // 關 HIZ 與看門狗
  ESP_RETURN_ON_ERROR(update_bits(REG_CHG_CTRL1, 0x01, 4, 0), kTag, "HIZ");
  ESP_RETURN_ON_ERROR(update_bits(REG_CHG_CTRL1, 0x03, 0, 0), kTag, "WDT");
  // IPRECHG = 12 × 20 mA = 240 mA
  ESP_RETURN_ON_ERROR(update_bits(REG_IPRECHG_LO, 0x0F, 4, 0x0C), kTag, "iprechg lo");
  ESP_RETURN_ON_ERROR(update_bits(REG_IPRECHG_HI, 0x01, 0, 0x00), kTag, "iprechg hi");
  // ITERM = 6 × 10 mA = 60 mA
  ESP_RETURN_ON_ERROR(update_bits(REG_ITERM_LO, 0x1F, 3, 0x06), kTag, "iterm lo");
  ESP_RETURN_ON_ERROR(update_bits(REG_ITERM_HI, 0x01, 0, 0x00), kTag, "iterm hi");
  // VREG = 4400 mV（恒壓截止）
  ESP_RETURN_ON_ERROR(set_vreg_hw_mv(kVregMv), kTag, "default vreg");
  g_vreg_now_mv = kVregMv;
  // 充電電流（原廠先寫預設 500，再由板級依設定改寫；這裡直接寫最後的值）
  ESP_RETURN_ON_ERROR(set_ichg(ichg_ma), kTag, "ichg");
  // 廠商私有初始化序列（參考驅動）
  unlock_private(true);
  write_byte(0x86, 0x06);
  write_byte(0x3A, 0x10);
  write_byte(0x46, 0x20);
  unlock_private(false);
  update_bits(REG_CHG_CTRL0, 0x01, 0, 1);
  update_bits(REG_CHG_CTRL3, 0x01, 2, 0);  // BATFET_DLY=0
  update_bits(0x1A, 0x01, 7, 1);
  update_bits(0x23, 0x07, 2, 0x07);
  update_bits(0x24, 0x01, 3, 1);
  // 上電打開充電使能（原廠 hw_init_defaults 之後板級再呼叫 enable_charge：清 HIZ、設 EN_CHG）
  ESP_RETURN_ON_ERROR(update_bits(REG_CHG_CTRL1, 0x01, 5, 1), kTag, "EN_CHG");
  return ESP_OK;
}

}  // namespace

bool charger_init(i2c_master_bus_handle_t bus, uint32_t ichg_ma) {
  if (g_ready) {
    return true;
  }
  if (bus == nullptr) {
    return false;
  }
  // 原廠 MetalioPeriph_InitCx25601n：probe 100 ms，讀不到（舊板）就跳過
  if (i2c_master_probe(bus, ML_I2C_ADDR_CX25601N, 100) != ESP_OK) {
    ESP_LOGI(kTag, "CX25601N not found at 0x%02x, skipping", ML_I2C_ADDR_CX25601N);
    return false;
  }
  if (g_lock == nullptr) {
    g_lock = xSemaphoreCreateMutex();
  }
  i2c_device_config_t cfg = {};
  cfg.dev_addr_length = I2C_ADDR_BIT_LEN_7;
  cfg.device_address = ML_I2C_ADDR_CX25601N;
  cfg.scl_speed_hz = kSpeedHz;
  if (i2c_master_bus_add_device(bus, &cfg, &g_dev) != ESP_OK) {
    g_dev = nullptr;
    return false;
  }
  uint8_t part = 0;
  if (read_byte(REG_PART_INFO, &part) != ESP_OK) {
    ESP_LOGW(kTag, "PART_INFO(0x38) read failed");
    return false;
  }
  if (hw_init_defaults(ichg_ma) != ESP_OK) {
    ESP_LOGW(kTag, "init failed");
    return false;
  }
  g_ready = true;
  if (xTaskCreate(vreg_task, "cx25601n_vreg", 3072, nullptr, 5, nullptr) != pdPASS) {
    ESP_LOGW(kTag, "maintenance task not started");
  }
  ESP_LOGI(kTag, "charge ON, ichg=%u mA", static_cast<unsigned>(ichg_ma));
  return true;
}

bool charger_ready() { return g_ready; }

bool charger_vbus_stat(uint8_t *stat) {
  if (!g_ready || stat == nullptr) {
    return false;
  }
  uint8_t v = 0;
  if (get_vbus_stat(&v) != ESP_OK) {
    return false;
  }
  *stat = v;
  return true;
}

bool charger_chg_stat(uint8_t *stat) {
  if (!g_ready || stat == nullptr) {
    return false;
  }
  uint8_t v = 0;
  if (get_chrg_stat(&v) != ESP_OK) {
    return false;
  }
  *stat = v;
  return true;
}

bool charger_status_raw(uint8_t *raw) {
  if (!g_ready || raw == nullptr) {
    return false;
  }
  uint8_t v = 0;
  xSemaphoreTake(g_lock, portMAX_DELAY);
  const esp_err_t err = read_bits(REG_STATUS1, 0xFF, 0, &v);
  xSemaphoreGive(g_lock);
  if (err != ESP_OK) {
    return false;
  }
  *raw = v;
  return true;
}

void charger_suspend_for_sleep() { g_paused = true; }
void charger_resume_after_sleep() { g_paused = false; }

}  // namespace board
