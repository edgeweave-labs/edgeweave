# 節點核心（firmware/node_core，可攜 C）＋場景渲染器（scene/，和模擬器同一份原始碼）＋ BorrowLink 的 driver 膠水。
# 這個元件只是把 repo 裡原本的原始碼編進來，不複製檔案（和 epd154g 的 edgeweave_node 同一個做法）。
get_filename_component(EW_ROOT "${CMAKE_CURRENT_LIST_DIR}/../../../../.." ABSOLUTE)
set(BL "${EW_ROOT}/deps/borrowlink")
file(GLOB NODE_SRCS "${EW_ROOT}/firmware/node_core/*.c")
idf_component_register(
    SRCS ${NODE_SRCS}
         "${EW_ROOT}/scene/weave_scene.c"
         "${EW_ROOT}/scene/font_data.c"
         "${BL}/adapters/common/bl_driver.c"
    INCLUDE_DIRS "${EW_ROOT}/firmware/node_core" "${EW_ROOT}/scene" "${BL}/adapters/common" "${EW_GEN_DIR}"
    REQUIRES borrowlink
)
