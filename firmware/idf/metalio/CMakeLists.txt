cmake_minimum_required(VERSION 3.16)

# 由 `bin/weave device build` 傳進來（見 cli/device.py）：
#   EW_GEN_DIR     產生檔目錄（weave_contract.h、board_metalio.h）
#   EW_CONFIG_DIR  放 edgeweave_config.h 的目錄（Wi-Fi、Hub 位址、節點名稱與金鑰；不在 repo 裡）
if(NOT DEFINED EW_GEN_DIR OR NOT DEFINED EW_CONFIG_DIR)
    message(FATAL_ERROR "請用 bin/weave device build 建置（需要 EW_GEN_DIR 與 EW_CONFIG_DIR）；直接跑 idf.py 會缺產生檔與設定。")
endif()

get_filename_component(EW_ROOT "${CMAKE_CURRENT_LIST_DIR}/../../.." ABSOLUTE)
list(APPEND EXTRA_COMPONENT_DIRS "${EW_ROOT}/deps/borrowlink")
list(APPEND EXTRA_COMPONENT_DIRS "${EW_ROOT}/deps/molt")
list(APPEND EXTRA_COMPONENT_DIRS "${EW_ROOT}/firmware/idf/common")   # 兼容層（node_core ↔ Molt）、fbstore、離線中文字型（ew_font／ew_fonts），所有板子共用；見 DESIGN.md「韌體分層」

# 只編用得到的元件（預設會編幾乎整個框架）
set(COMPONENTS main edgeweave_node metalio_board ew_compat ew_fbstore ew_runtime ew_font ew_fonts ew_system_idf borrowlink esptool_py nvs_flash esp_wifi esp_netif esp_event lwip
               esp_timer driver esp_driver_gpio esp_driver_spi esp_driver_i2c esp_lcd esp_rom heap esp_partition esp_psram)

# 產生內嵌字型（tools/ewfont.py）要 Pillow：用主機的 python3，不是 ESP-IDF 自己的 python 環境（那裡沒有 Pillow）
set(EW_HOST_PYTHON "/usr/bin/python3" CACHE FILEPATH "有 Pillow 的主機 python（產生字型用）")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
# 節點核心的容量（接收緩衝 128 KiB、framebuffer 384,000 bytes、128 個元素）：所有元件（node_core 與 app_main）都要看到同一組值，
# 所以用 -include 帶進每一個編譯單元。node 結構與 framebuffer 由 app_main 放 PSRAM。
idf_build_set_property(COMPILE_OPTIONS "-include${CMAKE_CURRENT_LIST_DIR}/node_limits.h" APPEND)
project(edgeweave_metalio)
# 產生的 dependencies.lock 放在建置目錄，不要弄髒原始碼樹
idf_build_set_property(DEPENDENCIES_LOCK "${CMAKE_BINARY_DIR}/dependencies.lock")
