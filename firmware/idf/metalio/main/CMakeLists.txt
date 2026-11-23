# 救援映像（EW_RESCUE_IMAGE，放進 factory 分區，上限 0x300000）是同一份原始碼的精簡建置：只有 Wi-Fi、node_core、Molt 收 OTA 和一張救援畫面。
# 規矩：之後加進主映像的重東西（裝置端 runtime 的自我測試、字型、系統層、系統 app）一律放進下面 else() 那一支，救援分支只准列救援用的檔案；
# 建置時 weave device build --rescue 會檢查大小放得進 factory。（元件的 PRIV_REQUIRES 在 CMake 的早期階段展開、讀不到 Kconfig，
# 所以救援映像不是靠「不依賴」而是靠「不引用」：沒人引用的元件連結時整個被丟掉；救援映像的原始碼因此不能 include 它們的標頭。）
set(MAIN_SRCS "app_main.cpp" "core_lock.c" "drill_main.c")
if(CONFIG_EW_RESCUE_IMAGE)
    list(APPEND MAIN_SRCS "rescue_main.c")
else()
    if(CONFIG_EW_RT_SELFTEST)
        list(APPEND MAIN_SRCS "rt_selftest.c")
    endif()
    # EW_M0_BENCH（試驗，預設關）：多編 m0_bench.c 與用 tools/m0_font_subset.py 產生的字型 C 檔（預設 /var/tmp/m0_font.c，不進 git；EW_M0_FONT_C 環境變數可改路徑）。
    if(CONFIG_EW_M0_BENCH)
        set(M0_FONT_C "/var/tmp/m0_font.c")
        if(DEFINED ENV{EW_M0_FONT_C})
            set(M0_FONT_C "$ENV{EW_M0_FONT_C}")
        endif()
        if(NOT EXISTS "${M0_FONT_C}")
            message(FATAL_ERROR "EW_M0_BENCH 要用字型 C 檔：${M0_FONT_C} 不存在。先跑 /usr/bin/python3 tools/m0_font_subset.py --px 20 --out ${M0_FONT_C}（docs/metalio-m0-bench.md）。")
        endif()
        list(APPEND MAIN_SRCS "m0_bench.c" "${M0_FONT_C}")
    endif()
endif()

idf_component_register(
    SRCS ${MAIN_SRCS}
    INCLUDE_DIRS "." "${EW_GEN_DIR}" "${EW_CONFIG_DIR}"
    PRIV_REQUIRES edgeweave_node metalio_board ew_compat ew_fbstore ew_runtime nvs_flash esp_wifi esp_netif esp_event lwip esp_timer esp_partition driver esp_hw_support esp_system heap
)
