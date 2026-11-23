# 韌體內嵌的備用字型（離線中文）：建置時用 tools/ewfont.py 產生 EWF1 字型檔（16／28 px 標準字集、96 px 數字），
# 以 EMBED_FILES 放進 flash 唯讀區（mmap 讀、零 RAM）。字型檔不進 git；授權在 firmware/fonts/LICENSE-font。
# 產生要 Pillow：用主機的 /usr/bin/python3（ESP-IDF 自己的 python 環境沒有 Pillow）；EW_HOST_PYTHON 可改。
# 元件的 CMakeLists 在 ESP-IDF 的「找相依」階段也會被讀一次（script 模式，不能下 file(GLOB CONFIGURE_DEPENDS)／add_custom_command）：只在真正建置時做產生。
set(EW_FONT_FILES "")
if(NOT CMAKE_BUILD_EARLY_EXPANSION)
    get_filename_component(EW_ROOT "${CMAKE_CURRENT_LIST_DIR}/../../../.." ABSOLUTE)
    set(EW_HOST_PYTHON "/usr/bin/python3" CACHE FILEPATH "有 Pillow 的主機 python（產生字型用）")
    if(NOT EXISTS "${EW_HOST_PYTHON}")
        message(FATAL_ERROR "找不到 ${EW_HOST_PYTHON}：產生字型需要有 Pillow 的 python3（-DEW_HOST_PYTHON=…）。")
    endif()

    set(EW_FONT_OUT "${CMAKE_CURRENT_BINARY_DIR}/fonts")
    file(GLOB_RECURSE EW_SYSAPP_FILES CONFIGURE_DEPENDS "${EW_ROOT}/firmware/sysapps/*.lua" "${EW_ROOT}/firmware/sysapps/*.toml")
    foreach(spec "16;std;ew_text16" "28;std;ew_text28" "96;digits;ew_digits96")
        list(GET spec 0 px)
        list(GET spec 1 charset)
        list(GET spec 2 name)
        set(out "${EW_FONT_OUT}/${name}.ewf")
        add_custom_command(
            OUTPUT "${out}"
            COMMAND ${CMAKE_COMMAND} -E make_directory "${EW_FONT_OUT}"
            COMMAND "${EW_HOST_PYTHON}" "${EW_ROOT}/tools/ewfont.py" build --px ${px} --set ${charset} --out "${out}"
            DEPENDS "${EW_ROOT}/tools/ewfont.py" "${EW_ROOT}/sim/raster.py" ${EW_SYSAPP_FILES}
            COMMENT "字型 ${name}.ewf（${px} px，${charset}）"
            VERBATIM)
        list(APPEND EW_FONT_FILES "${out}")
    endforeach()
endif()

idf_component_register(
    SRCS "ew_fonts.c"
    INCLUDE_DIRS "include"
    REQUIRES ew_font
    EMBED_FILES ${EW_FONT_FILES}
)
