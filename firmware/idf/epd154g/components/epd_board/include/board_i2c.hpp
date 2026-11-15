// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/include/board_i2c.hpp).
// Local changes: removed rtc_read/rtc_set and the app_snapshot.hpp include.
// Shared I2C bus: SDA=GPIO47, SCL=GPIO48, 300 kHz per device.
// Devices on the board: PCF85063 RTC @0x51 (not used by EdgeWeave), SHTC3 @0x70, ES8311 codec @0x18 (not used).
#pragma once

#include <cstdint>

namespace board {

bool i2c_init();

// The shared bus handle, for drivers that want to join the existing bus rather
// than install their own. Two I2C drivers cannot share a port, so anything else
// on this bus must go through here.
void* i2c_bus_handle();

// Probes every 7-bit address and writes the ones that ACK into `found`.
// Returns how many were written (capped at `capacity`).
int i2c_scan(uint8_t* found, int capacity);

struct Shtc3Reading {
  float temperature_c = 0.0f;
  float humidity_pct = 0.0f;
  bool ok = false;
};

Shtc3Reading shtc3_read();

}  // namespace board
