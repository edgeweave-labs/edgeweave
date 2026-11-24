// microSD 掛載。原廠 `MetalioPeriph_InitSdCard`（periph/metalio_board_periph.cc）：SDMMC 1 位元、DAT3 上拉保持高、掛 FAT；
// 這裡照同樣的腳位與模式，差別見 SOURCE.md 偏差 58（不格式化、掛不上不重試、不做 USB 隨身碟）。
#include "board_sd.hpp"

#include "driver/sdmmc_host.h"
#include "esp_log.h"
#include "esp_vfs_fat.h"
#include "metalio_pins.h"
#include "sdmmc_cmd.h"

namespace board {

static const char *TAG = "board_sd";

bool sd_mount(const char *mount_point) {
  sdmmc_host_t host = SDMMC_HOST_DEFAULT();
  host.flags = SDMMC_HOST_FLAG_1BIT;
  host.max_freq_khz = SDMMC_FREQ_DEFAULT;
  sdmmc_slot_config_t slot = SDMMC_SLOT_CONFIG_DEFAULT();
  slot.width = 1;
  slot.clk = static_cast<gpio_num_t>(ML_PIN_SD_CLK);
  slot.cmd = static_cast<gpio_num_t>(ML_PIN_SD_CMD);
  slot.d0 = static_cast<gpio_num_t>(ML_PIN_SD_D0);
  slot.flags |= SDMMC_SLOT_FLAG_INTERNAL_PULLUP;
  esp_vfs_fat_sdmmc_mount_config_t cfg = {};
  cfg.format_if_mount_failed = false;  // 卡是使用者的：認不得就不掛，絕不格式化
  cfg.max_files = 8;
  cfg.allocation_unit_size = 16 * 1024;
  sdmmc_card_t *card = nullptr;
  const esp_err_t e = esp_vfs_fat_sdmmc_mount(mount_point, &host, &slot, &cfg, &card);
  if (e != ESP_OK) {
    ESP_LOGW(TAG, "sd card not mounted (%s)", esp_err_to_name(e));
    return false;
  }
  ESP_LOGI(TAG, "sd card mounted at %s: %s, %u MB", mount_point, card->cid.name,
           static_cast<unsigned>((static_cast<uint64_t>(card->csd.capacity) * card->csd.sector_size) >> 20));
  return true;
}

}  // namespace board
