// 面板讀回（診斷用，只讀）。指令格式的依據：
//  - AXS15231B 資料手冊 V0.5 §4.4.2 Read Cycle Sequence（第 82–83 頁圖）：CS 拉低後，主機在 D0 上送 4 個位元組
//    {0x03, 0x00, <暫存器>, 0x00}，之後晶片在 D1（DIN_SDA，cr_qspi_diomode=1 預設時是 MISO，見腳位表）回資料，
//    圖上命令與資料之間沒有 dummy 週期，整段 CS 不放開。寫入是同一個框架、第一個位元組換成 0x02（Espressif 驅動的 tx_param：
//    (0x02<<24)|(reg<<8)），所以讀取指令字是 (0x03<<24)|(reg<<8)。
//  - IDF 5.5.2 的 esp_lcd_panel_io_rx_param 在 SPI panel io 上可用（components/esp_lcd/spi/esp_lcd_panel_io_spi.c）：
//    先用 polling 送 lcd_cmd_bits(32) 位元的命令（單線、MOSI＝D0，高位元組在前）並保持 CS，再 half-duplex 讀 param_size 位元組（MISO＝D1）。
//    正好對上資料手冊的圖，不必另開 spi_device。
//  - 讀取時脈上限：§5.4.4 TSCYCR（讀）≥150 ns、TCSS（讀 CS 建立）≥60 ns、TSCC（讀 CS 保持）≥65 ns。
//    呼叫端要用 ≤6 MHz 的 IO（board_display.cpp 的 kReadPclkHz＝5 MHz）；40 MHz 的寫入 IO 讀不到。
// 備援：Espressif 驅動檔頭定義了 LCD_OPCODE_READ_CMD 0x0B（沒有用到）。資料手冊寫 0x03，所以先用 0x03；
// 整組都沒有回應時再試 0x0B（慣例上 0x0B＝fast read，後面多 8 個 dummy 時脈：多讀 1 個位元組丟掉第一個）。兩種的原始位元組都會印。
#include "board_panel_read.hpp"

#include <cstdint>
#include <cstring>

#include "esp_err.h"
#include "esp_log.h"
#include "panel_read_fmt.h"

namespace board {
namespace {

constexpr const char *kTag = "lcd";

struct ReadMode {
  const char *name;  // log 的 mode=
  uint32_t opcode;   // 命令第一個位元組
  size_t dummy;      // 資料前要丟掉的位元組數（8 個 dummy 時脈＝1 個位元組）
};
constexpr ReadMode kModes[] = {{"03", 0x03, 0}, {"0b", 0x0B, 1}};

alignas(4) uint8_t g_rx[16];  // 內部 DRAM（DMA 可用）；只在開機診斷用，單執行緒
int g_preferred = 0;          // 上一次有回應的模式；之後的階段先試它

esp_err_t read_reg(esp_lcd_panel_io_handle_t io, const ReadMode &m, uint8_t reg, uint8_t *out, size_t n) {
  const size_t total = n + m.dummy;
  if (total > sizeof(g_rx)) {
    return ESP_ERR_INVALID_SIZE;
  }
  memset(g_rx, 0, sizeof(g_rx));
  const int cmd = static_cast<int>((m.opcode << 24) | (static_cast<uint32_t>(reg) << 8));
  esp_err_t e = esp_lcd_panel_io_rx_param(io, cmd, g_rx, total);
  if (e == ESP_OK) {
    memcpy(out, g_rx + m.dummy, n);
  }
  return e;
}

esp_err_t read_set(esp_lcd_panel_io_handle_t io, const ReadMode &m, ew_panel_regs *r) {
  memset(r, 0, sizeof(*r));
  esp_err_t e = read_reg(io, m, 0x04, r->id, sizeof(r->id));
  if (e == ESP_OK) e = read_reg(io, m, 0x09, r->st, sizeof(r->st));
  if (e == ESP_OK) e = read_reg(io, m, 0x0A, &r->pm, 1);
  if (e == ESP_OK) e = read_reg(io, m, 0x0B, &r->madctl, 1);
  if (e == ESP_OK) e = read_reg(io, m, 0x0C, &r->colmod, 1);
  return e;
}

}  // namespace

bool panel_readback(esp_lcd_panel_io_handle_t io, const char *stage) {
  char line[256];
  ew_panel_regs r;
  ew_panel_regs last_silent = {};
  bool have_silent = false;
  for (int k = 0; k < 2; ++k) {
    const int mi = (g_preferred + k) % 2;
    esp_err_t e = read_set(io, kModes[mi], &r);
    if (e != ESP_OK) {
      ESP_LOGW(kTag, "panel-read stage=%s mode=%s rx_param failed: %s", stage, kModes[mi].name, esp_err_to_name(e));
      continue;
    }
    ew_panel_raw_line(line, sizeof(line), stage, kModes[mi].name, &r);
    ESP_LOGI(kTag, "%s", line);
    if (ew_panel_silent(&r)) {
      last_silent = r;
      have_silent = true;
      continue;
    }
    g_preferred = mi;
    ew_panel_decode_line(line, sizeof(line), stage, &r);
    ESP_LOGI(kTag, "%s", line);
    ew_panel_verdict_line(line, sizeof(line), stage, &r);
    ESP_LOGI(kTag, "%s", line);
    return true;
  }
  if (have_silent) {
    ew_panel_verdict_line(line, sizeof(line), stage, &last_silent);  // verdict=no-response
    ESP_LOGW(kTag, "%s", line);
  } else {
    ESP_LOGW(kTag, "panel-read stage=%s verdict=error (rx_param failed in both modes, see lines above)", stage);
  }
  return false;
}

}  // namespace board
