idf_component_register(
    SRCS "app_main.cpp"
    INCLUDE_DIRS "." "${EW_GEN_DIR}" "${EW_CONFIG_DIR}"
    PRIV_REQUIRES edgeweave_node lcd_board lcd_ble nvs_flash esp_wifi esp_netif esp_event lwip esp_timer esp_partition driver esp_hw_support app_update esp_driver_usb_serial_jtag molt
)
