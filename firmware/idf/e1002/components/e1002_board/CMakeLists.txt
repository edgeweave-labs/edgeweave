# reTerminal E1002 的板子層：面板（ED2208）、按鍵、SHT40、電池、LED、蜂鳴器、深睡前後的腳位。
# 腳位、序列、時序的出處見 SOURCE.md；不碰 OTA、不碰 Molt（DESIGN.md 4.6）。e1002_logic 是純 C，主機上也編得過（tests/test_e1002_board.py）。
idf_component_register(
    SRCS
        "e1002_logic.c"
        "ed2208.c"
        "board_display.cpp"
        "board_keys.cpp"
        "board_sensors.cpp"
        "board_outputs.cpp"
        "board_power.cpp"
    INCLUDE_DIRS
        "include"
        "."
    PRIV_REQUIRES
        driver
        esp_adc
        esp_timer
        esp_hw_support
        esp_driver_gpio
)
