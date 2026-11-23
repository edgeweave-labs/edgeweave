// Metalio E-Ink 4 的腳位與位址。逐項照抄 boards/metalio-e-ink4.toml 的 [pins.*]（出處 [CZ]＝原廠 config.h／README §7，[DEV]＝實機 log），
// tests/test_metalio_board.py 核對兩邊一致。要改腳位先改 toml（先確認出處）。
#ifndef METALIO_PINS_H
#define METALIO_PINS_H

// 電子紙（SPI3、10 MHz、mode 0）[CZ config.h]
#define ML_PIN_EPD_MOSI 8
#define ML_PIN_EPD_SCLK 14
#define ML_PIN_EPD_CS 45
#define ML_PIN_EPD_DC 13
#define ML_PIN_EPD_RST 18
#define ML_PIN_EPD_BUSY 9
#define ML_EPD_SPI_HZ 10000000

// I2C0 [CZ config.h]
#define ML_PIN_I2C_SDA 41
#define ML_PIN_I2C_SCL 42
#define ML_I2C_ADDR_TCA9555 0x20
#define ML_I2C_ADDR_CST816S 0x15
#define ML_I2C_ADDR_BQ27220 0x55
#define ML_I2C_ADDR_CX25601N 0x6B
#define ML_I2C_ADDR_PCF8563 0x51   /* [CZ README §7.3] */

// 其他 [CZ config.h]
#define ML_PIN_TOUCH_INT 1
#define ML_PIN_EXP_INT 2
#define ML_PIN_SD_CLK 38
#define ML_PIN_SD_CMD 40
#define ML_PIN_SD_D0 39
#define ML_PIN_SD_DAT3 46
#define ML_PIN_BOOT 0
#define ML_PIN_POWER 3
#define ML_PIN_VIBE 44
#define ML_PIN_MODEM_TX 12
#define ML_PIN_MODEM_RX 11
#define ML_PIN_MODEM_MRDY 21
#define ML_PIN_MODEM_SRDY 5

// TCA9555 腳：Port0 的 bit N＝N、Port1 的 bit N＝8+N（io_index）[CZ IOExpander.hpp]
#define ML_EXP_USB_MUX_SEL (1u << 0)      // P0.0 輸出：高＝燒錄／除錯、低＝USB 鏡頭
#define ML_EXP_PA_SWITCH (1u << 1)        // P0.1 輸出：0＝ESP32
#define ML_EXP_PA (1u << 4)               // P0.4 輸出：功放，開機關
#define ML_EXP_SCREEN_SOCKET_PWR (1u << 5) // P0.5 輸出
#define ML_EXP_MAIN_PWR (1u << 6)         // P0.6 輸出
#define ML_EXP_VOL_DOWN (1u << 7)         // P0.7 輸入，低有效
#define ML_EXP_VOL_UP (1u << 8)           // P1.0 輸入，低有效
#define ML_EXP_TOUCH_RST (1u << 9)        // P1.1 輸出，低有效
#define ML_EXP_PWR_KEY_PULSE (1u << 11)   // P1.3 輸出：軟體關機脈衝，空閒高
#define ML_EXP_ACCEL_INT (1u << 12)       // P1.4 輸入

// 開機方向遮罩 [DEV 開機 log：TCA9555 ready addr=0x20 out=0x0a73 in=0x1180]
#define ML_EXP_OUT_MASK 0x0A73u
#define ML_EXP_IN_MASK 0x1180u

#endif
