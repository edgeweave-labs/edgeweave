// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/epaper_port.h).
// Local changes: none (verbatim).
// Vendored from waveshareteam/ESP32-S3-ePaper-1.54G @ main
//   Example/ESP-IDF_5.5.1/09_E_Paper_Test/components/epaper_port/epaper_port.h
//
// LOCAL MODIFICATIONS (keep this list current when re-syncing upstream):
//  1. Added <stdint.h>. Upstream uses uint8_t without including it and only
//     compiles by accident of include order.
//  2. Removed the duplicated colour block and the BLUE/GREEN defines. The
//     framebuffer is 2 bits per pixel, so those values cannot be represented;
//     they are leftovers copied from a 6-colour panel driver.
//  3. Added epaper_port_init_fast(), ported from the Arduino driver. Upstream's
//     ESP-IDF port only implements the normal-refresh init.
#ifndef EPAPER_PORT_H
#define EPAPER_PORT_H

#include <stdint.h>

// Colour indices. 2 bits per pixel — four values, no more.
#define EPD_1IN54G_BLACK  0x0  /// 00
#define EPD_1IN54G_WHITE  0x1  /// 01
#define EPD_1IN54G_YELLOW 0x2  /// 10
#define EPD_1IN54G_RED    0x3  /// 11

#define EXAMPLE_LCD_WIDTH  200
#define EXAMPLE_LCD_HEIGHT 200

// Row stride in bytes: four pixels packed per byte, MSB-first.
#define EPD_ROW_STRIDE  (EXAMPLE_LCD_WIDTH / 4)
#define EPD_BUFFER_SIZE (EPD_ROW_STRIDE * EXAMPLE_LCD_HEIGHT)

#ifdef __cplusplus
extern "C" {
#endif

// Normal waveform: ~20s, settles pigments fully.
void epaper_port_init(void);

// Forced hot-temperature waveform: ~15s, at the cost of ghosting. Callers must
// fall back to epaper_port_init() periodically to clear the accumulation.
void epaper_port_init_fast(void);

// Same as epaper_port_init_fast() but with the forced-temperature byte exposed.
// Higher values select a hotter waveform table and therefore a shorter refresh,
// at the cost of pigments settling less completely. 0x5D is what Waveshare's
// own fast init uses; anything above it is unexplored territory on this panel
// and must be judged by eye, not assumed.
void epaper_port_init_fast_tuned(uint8_t forced_temperature);

void epaper_port_clear(uint8_t color);
void epaper_port_display(const uint8_t *Image);
void epaper_port_sleep(void);

#ifdef __cplusplus
}
#endif

#endif  // !EPAPER_PORT_H
