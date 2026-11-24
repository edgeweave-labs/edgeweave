# 救援映像（EW_RESCUE_IMAGE，放進 factory 分區，上限 0x300000）是同一份原始碼的精簡建置：只有 Wi-Fi、node_core、Molt 收 OTA 和一張救援畫面。
# 規矩：之後加進主映像的重東西（裝置端 runtime 的自我測試、字型、系統層、系統 app）一律放進下面 else() 那一支，救援分支只准列救援用的檔案；
# 建置時 weave device build --rescue 會檢查大小放得進 factory。（元件的 PRIV_REQUIRES 在 CMake 的早期階段展開、讀不到 Kconfig，
# 所以救援映像不是靠「不依賴」而是靠「不引用」：沒人引用的元件連結時整個被丟掉；救援映像的原始碼因此不能 include 它們的標頭。）
# EW_M0_BENCH（試驗，預設關）：多編 m0_bench.c，並在建置時用 tools/ewfont.py 產生試驗用的 20 px 字型檔（嵌進映像）與原文 C 檔（見 docs/metalio-m0-bench.md）。
get_filename_component(EW_SYSTEM_DIR "${CMAKE_CURRENT_LIST_DIR}/../../../ew_system" ABSOLUTE)
set(MAIN_SRCS "app_main.cpp" "core_lock.c" "drill_main.c")
set(MAIN_EMBED "")
if(CONFIG_EW_RESCUE_IMAGE)
    list(APPEND MAIN_SRCS "rescue_main.c")
else()
    list(APPEND MAIN_SRCS "font_card.c" "system_main.cpp")   # 系統層與板子的接線：只有主映像
    # 電源與時鐘（T4）：待機、light sleep、電源鍵關機、RTC＋SNTP。救援映像不要（它要一直醒著、不依賴時間）。
    # 電源政策（可攜純函式 firmware/ew_system/power_policy.c）和系統層一起編在 ew_system_idf 元件裡。
    list(APPEND MAIN_SRCS "power_main.cpp" "clock_main.cpp" "panic_main.cpp")
    if(CONFIG_EW_RT_SELFTEST)
        list(APPEND MAIN_SRCS "rt_selftest.c")
    endif()
    if(CONFIG_EW_EPD_BENCH)
        list(APPEND MAIN_SRCS "epd_bench.cpp")   # 電子紙刷新量測（試驗，預設關；docs/metalio-epd-bench.md）
    endif()
    if(NOT CMAKE_BUILD_EARLY_EXPANSION AND CONFIG_EW_M0_BENCH)
        get_filename_component(EW_ROOT "${CMAKE_CURRENT_LIST_DIR}/../../../.." ABSOLUTE)
        set(M0_OUT "${CMAKE_CURRENT_BINARY_DIR}/m0")
        set(M0_FONT "${M0_OUT}/m0_font.ewf")
        set(M0_TEXT_C "${M0_OUT}/m0_text.c")
        add_custom_command(
            OUTPUT "${M0_FONT}" "${M0_TEXT_C}"
            COMMAND ${CMAKE_COMMAND} -E make_directory "${M0_OUT}"
            COMMAND "${EW_HOST_PYTHON}" "${EW_ROOT}/tools/ewfont.py" build --px 20 --set m0 --out "${M0_FONT}"
            COMMAND "${EW_HOST_PYTHON}" "${EW_ROOT}/tools/ewfont.py" m0-text --out "${M0_TEXT_C}"
            DEPENDS "${EW_ROOT}/tools/ewfont.py" "${EW_ROOT}/docs/metalio-m0-bench.md"
            COMMENT "M0 試驗用的字型與原文"
            VERBATIM)
        list(APPEND MAIN_SRCS "m0_bench.c" "${M0_TEXT_C}")
        list(APPEND MAIN_EMBED "${M0_FONT}")
    endif()
endif()

idf_component_register(
    SRCS ${MAIN_SRCS}
    INCLUDE_DIRS "." "${EW_GEN_DIR}" "${EW_CONFIG_DIR}" "${EW_SYSTEM_DIR}"
    PRIV_REQUIRES edgeweave_node metalio_board ew_compat ew_fbstore ew_runtime ew_font ew_fonts ew_system_idf nvs_flash esp_wifi esp_netif esp_event lwip esp_timer esp_partition driver esp_hw_support esp_system heap espcoredump
    EMBED_FILES ${MAIN_EMBED}
)
