# EW_M0_BENCH（試驗，預設關）：多編 m0_bench.c，並在建置時用 tools/ewfont.py 產生試驗用的 20 px 字型檔（嵌進映像）與原文 C 檔（見 docs/metalio-m0-bench.md）。
set(MAIN_SRCS "app_main.cpp" "core_lock.c" "font_card.c")
set(MAIN_EMBED "")
if(CONFIG_EW_RT_SELFTEST)
    list(APPEND MAIN_SRCS "rt_selftest.c")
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

idf_component_register(
    SRCS ${MAIN_SRCS}
    INCLUDE_DIRS "." "${EW_GEN_DIR}" "${EW_CONFIG_DIR}"
    PRIV_REQUIRES edgeweave_node metalio_board ew_compat ew_fbstore ew_runtime ew_font ew_fonts nvs_flash esp_wifi esp_netif esp_event lwip esp_timer esp_partition driver esp_hw_support esp_system heap
    EMBED_FILES ${MAIN_EMBED}
)
