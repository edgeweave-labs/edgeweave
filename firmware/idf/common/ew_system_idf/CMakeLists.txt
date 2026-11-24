# 裝置端系統層的 ESP-IDF 元件：可攜 C（firmware/ew_system）原位編進來，加上這裡的黏合（ui task、互斥鎖、PSRAM、字型來源）。
# 系統 app（firmware/sysapps）與契約目錄在建置時由 runtime/embed_apps.py 嵌成 sysapps_table.c：app 跟著韌體映像 OTA、一起回滾，
# 不靠 USB 寫 sys 分區交付任何功能。測試用的 app（tests/sysapps）只有 Kconfig EW_SYS_TESTAPPS 打開才帶，正式版沒有。
# 小工具快照與首頁版面存在 sys 分區（FAT，掛在 /sys；見 ew_system_idf.c）。
# 救援映像（EW_RESCUE_IMAGE）不引用這個元件：連結時整個被丟掉（見 firmware/idf/metalio/main/CMakeLists.txt）。
get_filename_component(EW_ROOT "${CMAKE_CURRENT_LIST_DIR}/../../../.." ABSOLUTE)
set(SYS_DIR "${EW_ROOT}/firmware/ew_system")
file(GLOB SYS_SRCS "${SYS_DIR}/*.c")    # 系統層（SDK）：只有這一層的檔案；板子自己的 shell 與畫面（firmware/ew_system/metalio）由板子的 main 元件編進去

set(SYS_TABLE "")
if(NOT CMAKE_BUILD_EARLY_EXPANSION)
    set(EW_HOST_PYTHON "/usr/bin/python3" CACHE FILEPATH "主機的 python3（產生字型與系統 app 表用）")
    set(APP_DIRS "${EW_ROOT}/firmware/sysapps")
    file(GLOB_RECURSE APP_FILES CONFIGURE_DEPENDS "${EW_ROOT}/firmware/sysapps/*.lua" "${EW_ROOT}/firmware/sysapps/*.toml")
    if(CONFIG_EW_SYS_TESTAPPS)
        list(APPEND APP_DIRS "${EW_ROOT}/tests/sysapps")
        file(GLOB_RECURSE TEST_APP_FILES CONFIGURE_DEPENDS "${EW_ROOT}/tests/sysapps/*.lua" "${EW_ROOT}/tests/sysapps/*.toml")
        list(APPEND APP_FILES ${TEST_APP_FILES})
    endif()
    set(SYS_TABLE "${CMAKE_CURRENT_BINARY_DIR}/sysapps_table.c")
    add_custom_command(
        OUTPUT "${SYS_TABLE}"
        COMMAND ${CMAKE_COMMAND} -E env PYTHONDONTWRITEBYTECODE=1 "${EW_HOST_PYTHON}" "${EW_ROOT}/tools/embed_sysapps.py" "${SYS_TABLE}" ${APP_DIRS}
        DEPENDS "${EW_ROOT}/tools/embed_sysapps.py" "${EW_ROOT}/runtime/embed_apps.py" "${EW_ROOT}/runtime/app_manifest.py" "${EW_ROOT}/hub/apppack.py" "${EW_ROOT}/contract/capabilities.toml" "${EW_ROOT}/hub/apphost.py" ${APP_FILES}
        COMMENT "tools/embed_sysapps.py：系統 app 與契約目錄轉成 C"
        VERBATIM)
endif()

idf_component_register(
    SRCS "ew_system_idf.c" ${SYS_SRCS}
    INCLUDE_DIRS "include" "${SYS_DIR}"
    REQUIRES edgeweave_node ew_runtime ew_font ew_fonts
    PRIV_REQUIRES esp_timer heap esp_system fatfs wear_levelling vfs esp_http_client esp-tls esp_netif mbedtls
)
if(NOT CMAKE_BUILD_EARLY_EXPANSION)
    target_sources(${COMPONENT_LIB} PRIVATE "${SYS_TABLE}")
endif()
