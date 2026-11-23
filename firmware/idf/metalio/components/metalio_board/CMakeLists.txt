# Metalio E-Ink 4 的板子層：面板（SSD1677）、觸控（CST816S）、TCA9555、BQ27220、CX25601N、按鍵、震動。
# 腳位、序列、時序的出處見 SOURCE.md；不碰 OTA、不碰 Molt（DESIGN.md 4.6）。metalio_logic 是純 C，主機上也編得過（tests/test_metalio_board.py）。
idf_component_register(
    SRCS
        "metalio_logic.c"
        "ssd1677.c"
        "tca9555.cpp"
        "board_i2c.cpp"
        "board_power.cpp"
        "charger.cpp"
        "board_display.cpp"
        "board_touch.cpp"
        "board_keys.cpp"
        "board_rtc.cpp"
    INCLUDE_DIRS
        "include"
        "."
    PRIV_REQUIRES
        driver
        esp_driver_gpio
        esp_driver_spi
        esp_driver_i2c
        esp_lcd
        esp_timer
        esp_rom
        esp_hw_support
        heap
)
