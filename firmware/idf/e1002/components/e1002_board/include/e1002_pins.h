// reTerminal E1002 的腳位：這個檔案是韌體裡「唯一」寫腳位數字的地方；boards/seeed-reterminal-e1002.toml 的 [pins.*] 是資料來源，
// tests/test_e1002_board.py 逐項核對兩邊一致，並對照 SPEC-E1002 的出處表（原理圖 V1.2、Seeed_GFX@592af1f、Zephyr main）。
// 版次：Seeed reTerminal E1002 V1.2（原理圖 202004321_reTerminal_E1002_V1_2_SCH_251120.pdf）。不要拿別的板子或別的版次的腳位來改。
#ifndef E1002_PINS_H
#define E1002_PINS_H

/* 電子紙（SPI2，和 SD 卡共用 SCK／MOSI／MISO） */
#define E1002_PIN_SCK 7
#define E1002_PIN_MISO 8
#define E1002_PIN_MOSI 9
#define E1002_PIN_EPD_CS 10
#define E1002_PIN_EPD_DC 11
#define E1002_PIN_EPD_RST 12     /* 低有效 */
#define E1002_PIN_EPD_BUSY 13    /* BUSY#：低＝忙、高＝閒（Seeed_GFX CHECK_BUSY：讀到高才離開） */

/* SD 卡（這次不用，但深睡前要關電） */
#define E1002_PIN_SD_CS 14
#define E1002_PIN_SD_DET 15      /* 低＝有卡 */
#define E1002_PIN_SD_EN 16       /* 高＝供電 */

/* 按鍵：上拉、按下為低。KEY1／KEY2 的左右語意待實機確認，所以用中性名 */
#define E1002_PIN_KEY0 3
#define E1002_PIN_KEY1 4
#define E1002_PIN_KEY2 5

#define E1002_PIN_BOOT 0          /* BOOT 鍵（原理圖第 5 頁 K4）：開機前按住＝ROM 下載模式；應用程式只用它進安全模式 */
#define E1002_PIN_LED 6          /* 綠燈，低電位才亮 */
#define E1002_PIN_BUZZER 45      /* 被動蜂鳴器：高電位推 NPN，LEDC PWM */
#define E1002_PIN_VBAT_ADC 1     /* ADC1 通道 0，分壓 ÷2 */
#define E1002_PIN_VBAT_EN 21     /* 量測前拉高 */

#define E1002_PIN_I2C0_SDA 19    /* SHT40 0x44、PCF8563 0x51 */
#define E1002_PIN_I2C0_SCL 20
#define E1002_PIN_I2C1_SDA 39    /* SY6974B 充電晶片 0x6B（原理圖第 3 頁；SPEC 表原本寫在 I2C0，Zephyr 與原理圖都在 I2C1） */
#define E1002_PIN_I2C1_SCL 40

#define E1002_PIN_UART0_TX 43    /* CH340 */
#define E1002_PIN_UART0_RX 44

#define E1002_SHT40_ADDR 0x44

#endif
