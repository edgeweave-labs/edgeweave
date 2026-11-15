// Copied into EdgeWeave from esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 (components/board_epd154g/include/board_display.hpp).
// Local changes: none (verbatim).
// Panel wrapper. Owns the power sequencing that the vendor driver does not.
#pragma once

#include <cstdint>

namespace board {

enum class Waveform { Full, Fast };

// Powers the rail, resets, and runs the chosen init sequence.
void display_begin(Waveform waveform);

// Fast waveform with an explicit forced-temperature byte, for sweeping how far
// the refresh time can be pushed before the image degrades.
void display_begin_tuned(uint8_t forced_temperature);

// Pushes a 10,000-byte framebuffer and blocks until the panel reports idle.
void display_push(const uint8_t* framebuffer);

// Deep-sleeps the panel and drops its power rail.
void display_end();

}  // namespace board
