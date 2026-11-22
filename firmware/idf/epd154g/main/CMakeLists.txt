idf_component_register(
    SRCS "app_main.cpp"
    INCLUDE_DIRS "." "${EW_GEN_DIR}" "${EW_CONFIG_DIR}"
    PRIV_REQUIRES edgeweave_node epd_board ew_compat ew_fbstore nvs_flash esp_wifi esp_netif esp_event lwip esp_timer esp_partition driver esp_hw_support esp_driver_usb_serial_jtag
)
