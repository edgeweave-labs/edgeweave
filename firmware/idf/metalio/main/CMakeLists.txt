# EW_M0_BENCH（試驗，預設關）：多編 m0_bench.c 與用 tools/m0_font_subset.py 產生的字型 C 檔（預設 /var/tmp/m0_font.c，不進 git；EW_M0_FONT_C 環境變數可改路徑）。
set(MAIN_SRCS "app_main.cpp" "core_lock.c")
if(CONFIG_EW_RT_SELFTEST)
    list(APPEND MAIN_SRCS "rt_selftest.c")
endif()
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

idf_component_register(
    SRCS ${MAIN_SRCS}
    INCLUDE_DIRS "." "${EW_GEN_DIR}" "${EW_CONFIG_DIR}"
    PRIV_REQUIRES edgeweave_node metalio_board ew_compat ew_fbstore ew_runtime nvs_flash esp_wifi esp_netif esp_event lwip esp_timer esp_partition driver esp_hw_support esp_system heap
)
