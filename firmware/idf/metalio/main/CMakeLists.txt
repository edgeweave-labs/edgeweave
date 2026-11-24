# 救援映像（EW_RESCUE_IMAGE，放進 factory 分區，上限 0x300000）是同一份原始碼的精簡建置：只有 Wi-Fi、node_core、Molt 收 OTA 和一張救援畫面。
# 規矩：之後加進主映像的重東西（裝置端 runtime 的自我測試、字型、系統層、系統 app）一律放進下面 else() 那一支，救援分支只准列救援用的檔案；
# 建置時 weave device build --rescue 會檢查大小放得進 factory。（元件的 PRIV_REQUIRES 在 CMake 的早期階段展開、讀不到 Kconfig，
# 所以救援映像不是靠「不依賴」而是靠「不引用」：沒人引用的元件連結時整個被丟掉；救援映像的原始碼因此不能 include 它們的標頭。）
get_filename_component(EW_SYSTEM_DIR "${CMAKE_CURRENT_LIST_DIR}/../../../ew_system" ABSOLUTE)
set(MAIN_SRCS "app_main.cpp" "core_lock.c" "drill_main.c")
if(CONFIG_EW_RESCUE_IMAGE)
    list(APPEND MAIN_SRCS "rescue_main.c")
else()
    list(APPEND MAIN_SRCS "font_card.c" "system_main.cpp")   # 系統層與板子的接線：只有主映像
    # 這塊板子的 shell（鍵、鎖定畫面的版面、電源的數字）與關機畫面：板子自己的檔案，系統層（SDK）不含
    list(APPEND MAIN_SRCS "${EW_SYSTEM_DIR}/metalio/metalio_shell.c" "${EW_SYSTEM_DIR}/metalio/shutdown_screen.c")
    # 電源與時鐘（T4）：待機、light sleep、電源鍵關機、RTC＋SNTP。救援映像不要（它要一直醒著、不依賴時間）。
    # 電源政策（可攜純函式 firmware/ew_system/power_policy.c）和系統層一起編在 ew_system_idf 元件裡。
    list(APPEND MAIN_SRCS "power_main.cpp" "clock_main.cpp" "panic_main.cpp")
    if(CONFIG_EW_RT_SELFTEST)
        list(APPEND MAIN_SRCS "rt_selftest.c")
    endif()
    if(CONFIG_EW_EPD_BENCH)
        list(APPEND MAIN_SRCS "epd_bench.cpp")   # 電子紙刷新量測（試驗，預設關；docs/metalio-epd-bench.md）
    endif()
endif()

idf_component_register(
    SRCS ${MAIN_SRCS}
    INCLUDE_DIRS "." "${EW_GEN_DIR}" "${EW_CONFIG_DIR}" "${EW_SYSTEM_DIR}" "${EW_SYSTEM_DIR}/metalio"
    PRIV_REQUIRES edgeweave_node metalio_board ew_compat ew_fbstore ew_runtime ew_font ew_fonts ew_system_idf nvs_flash esp_wifi esp_netif esp_event lwip esp_timer esp_partition driver esp_hw_support esp_system heap espcoredump
)
