# 3.49 的 BLE 承載：NimBLE GATT server，轉框邏輯見 board_ble.cpp 開頭註解。
# v1 只做 RELIABLE（Control＋Reliable Data），Realtime characteristic 先不開。
idf_component_register(
    SRCS
        "board_ble.cpp"
    INCLUDE_DIRS
        "include"
        "."
    PRIV_REQUIRES
        driver
        esp_timer
        freertos
        bt
        nvs_flash
)
