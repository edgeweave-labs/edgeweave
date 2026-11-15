# 電子紙板子的驅動：面板、電源、I2C／SHTC3、按鈕、電池。
# 從 esp32-s3-epaper-1.54 @ b8847e746acd4b16875f4bd8726a3339622694f9 的 components/board_epd154g 複製進來（逐檔來源與改動見 SOURCE.md），
# 不是路徑引用；那個 repo 不會被這裡動到。語音、OTA、remote log 等產品功能沒有拿。
idf_component_register(
    SRCS
        "epaper_port.c"
        "board_power.cpp"
        "board_display.cpp"
        "board_buttons.cpp"
        "board_i2c.cpp"
        "board_battery.cpp"
    INCLUDE_DIRS
        "include"
        "."
    PRIV_REQUIRES
        driver
        esp_adc
        esp_timer
)
