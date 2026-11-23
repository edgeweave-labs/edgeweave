PY ?= /usr/bin/python3
export PYTHONPATH := $(CURDIR)
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: all gen test clean firmware check-clean

all: gen build/libew_font.so build/libweave_scene.so build/weave-rt build/libborrowlink_wire.so build/libmolt_logring.so build/libe1002_logic.so build/libmetalio_logic.so build/libew_power.so build/libnode_refresh.so build/fw/edgeweave-node-host build/fw/edgeweave-node-host-349 build/fw/edgeweave-node-host-e1002 build/fw/edgeweave-node-host-e1002-default-limits build/fw/node-local-test build/fw/node-clock-test build/fw/edgeweave-sys-host build/fw/edgeweave-sys-host-shots
gen:
	$(PY) contract/gen.py

# 完整輸出在 build/test.log；螢幕上只留最後幾行（失敗時是失敗的測試名與原因）
test: all
	@mkdir -p build
	@$(PY) -W ignore::ResourceWarning -m unittest discover -s tests -t . > build/test.log 2>&1; rc=$$?; \
	  if [ $$rc -ne 0 ]; then grep -E "^(ERROR|FAIL):" build/test.log | head -20; fi; tail -n 4 build/test.log; exit $$rc

# 乾淨檢查：平台 repo 不能帶任何個人環境的東西（私人字眼、位址、個人信箱、examples/ 裡的非範例 app）；規則在 tools/check_clean.py
check-clean:
	@$(PY) tools/check_clean.py

clean:
	rm -rf build out

# ---- 連線層：把 BorrowLink 的 wire.c 編成 .so，給測試用 ctypes 交叉比對
build/libborrowlink_wire.so: deps/borrowlink/src/wire.c deps/borrowlink/include/borrowlink/borrowlink.h
	@mkdir -p build
	$(CC) -std=c11 -Wall -Wextra -Werror -fPIC -shared -Ideps/borrowlink/include $< -o $@

# ---- 遠端 log 的環形緩衝在 Molt（deps/molt/src/logring.c）：編成 .so，給測試用 ctypes 和 sim 的 Python 版逐一比對
MOLT_LOGRING = deps/molt/src/logring.c
build/libmolt_logring.so: $(MOLT_LOGRING) deps/molt/include/molt/logring.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ideps/molt/include $< -o $@

# ---- 電子紙「沒變就不刷新」與局部刷新的決策（firmware/node_core/node_refresh.c，純函式）：節點核心和模擬節點（sim/node.py 經 ctypes）用同一份
build/libnode_refresh.so: firmware/node_core/node_refresh.c firmware/node_core/node_refresh.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/node_core $< -o $@

# ---- 離線中文：點陣字型檔的解析、斷行與點陣化（firmware/ew_font，可攜 C；韌體與這裡的測試同一份原始碼）
build/libew_font.so: firmware/ew_font/ew_font.c firmware/ew_font/ew_font.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_font $< -o $@

# ---- 場景（C）：同一份原始碼之後編進韌體；這裡編成 .so 給 Python 與模擬器
SCENE_SRC = scene/weave_scene.c scene/font_data.c
build/libweave_scene.so: $(SCENE_SRC) scene/weave_scene.h build/gen/weave_contract.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Iscene -Ibuild/gen $(SCENE_SRC) -o $@

build/gen/weave_contract.h: contract/capabilities.toml contract/gen.py contract/types.py
	$(PY) contract/gen.py

# ---- app 執行器：Lua 5.4（vendored）＋ weave 模組
LUA_SRCS = $(wildcard deps/lua/src/*.c)
LUA_OBJS = $(patsubst deps/lua/src/%.c,build/lua/%.o,$(LUA_SRCS))
RT_LUA = $(sort $(wildcard runtime/lua/*.lua))

build/lua/%.o: deps/lua/src/%.c
	@mkdir -p build/lua
	$(CC) -std=gnu99 -O2 -DLUA_USE_POSIX -c $< -o $@

build/rt_embed.c: runtime/embed.py $(RT_LUA)
	@mkdir -p build
	$(PY) runtime/embed.py $@ $(RT_LUA)

# 可攜核心 rt_core.c ＋ Linux 平台 rt_linux.c（裝置版見 firmware/idf/common/ew_runtime）
build/weave-rt: runtime/rt_core.c runtime/rt_core.h runtime/rt_linux.c runtime/wcbor.c runtime/wcbor.h build/rt_embed.c $(LUA_OBJS)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -Ideps/lua/src -Iruntime runtime/rt_core.c runtime/rt_linux.c runtime/wcbor.c build/rt_embed.c $(LUA_OBJS) -lm -o $@

# ---- 節點韌體的 Linux 平台層（firmware/host）：節點核心（firmware/node_core）＋場景＋BorrowLink 的 C 端。
# 板子資料由 boards/*.toml 產生標頭（firmware/tools/gen_board.py）；這裡的 host 版用電子紙那塊。
FW_BOARD = waveshare-esp32-s3-epaper-1.54g
BL = deps/borrowlink
FW_CORE_SRC = $(wildcard firmware/node_core/*.c)
# 平台層（firmware/host）用 Molt 的 log 環形緩衝；node_core 本身不認識 Molt。
FW_MOLT_SRC = deps/molt/src/logring.c
FW_BL_SRC = $(BL)/src/wire.c $(BL)/src/session.c $(BL)/src/binding.c $(BL)/profiles/message.c $(BL)/adapters/common/bl_driver.c
FW_INC = -Ifirmware/node_core -Iscene -Ibuild/gen -I$(BL)/include -I$(BL)/adapters/common -Ideps/molt/include

build/gen/board_epd154g.h: boards/$(FW_BOARD).toml firmware/tools/gen_board.py build/gen/contract_defs.py
	$(PY) firmware/tools/gen_board.py $(FW_BOARD) $@

build/fw/edgeweave-node-host: firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) build/gen/board_epd154g.h firmware/node_core/node_core.h
	@mkdir -p build/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -DBOARD_HEADER='"board_epd154g.h"' $(FW_INC) \
	  firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) -o $@

LCD349_BOARD = waveshare-esp32-s3-touch-lcd-3.49

build/gen/board_lcd349.h: boards/$(LCD349_BOARD).toml firmware/tools/gen_board.py build/gen/contract_defs.py
	$(PY) firmware/tools/gen_board.py $(LCD349_BOARD) $@

build/fw/edgeweave-node-host-349: firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) build/gen/board_lcd349.h firmware/node_core/node_core.h
	@mkdir -p build/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -DBOARD_HEADER='"board_lcd349.h"' $(FW_INC) \
	  firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) -o $@

# node_core 本機入口（node_local_call／node_local_sample）的 C 測試驅動：假平台、沒有連線（tests/test_node_local.py）
build/fw/node-local-test: tests/c/node_local_test.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) build/gen/board_lcd349.h firmware/node_core/node_core.h
	@mkdir -p build/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -DBOARD_HEADER='"board_lcd349.h"' $(FW_INC) \
	  tests/c/node_local_test.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) -o $@

# sys.clock.now 經 node_core 本機入口的 C 測試驅動：用 Metalio 的板子描述（有宣告 sys.clock；容量用它自己的 node_limits.h）（tests/test_metalio_power.py）
build/gen/board_metalio.h: boards/metalio-e-ink4.toml firmware/tools/gen_board.py build/gen/contract_defs.py
	$(PY) firmware/tools/gen_board.py metalio-e-ink4 $@

build/fw/node-clock-test: tests/c/node_clock_test.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) build/gen/board_metalio.h firmware/node_core/node_core.h firmware/idf/metalio/node_limits.h
	@mkdir -p build/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -include firmware/idf/metalio/node_limits.h -DBOARD_HEADER='"board_metalio.h"' $(FW_INC) \
	  tests/c/node_clock_test.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) -o $@

# ---- 裝置端系統層（firmware/ew_system）在 Linux 上的模擬：node_core（Metalio 的板子）＋ew_system＋rt_core＋ew_font，和韌體同一份原始碼（tests/test_ew_system.py）
METALIO_BOARD = metalio-e-ink4
SYSAPP_FILES = $(shell find firmware/sysapps tests/sysapps -type f \( -name '*.lua' -o -name '*.toml' \) 2>/dev/null)
SYS_SRC = $(wildcard firmware/ew_system/*.c) firmware/ew_font/ew_font.c runtime/rt_core.c runtime/wcbor.c

# 系統 app（firmware/sysapps）與契約目錄嵌成 C；測試用的 app（tests/sysapps）只進這個模擬，韌體要 Kconfig EW_SYS_TESTAPPS 才帶
build/gen/sysapps_table.c: runtime/embed_apps.py contract/capabilities.toml hub/apphost.py $(SYSAPP_FILES)
	@mkdir -p build/gen
	$(PY) runtime/embed_apps.py $@ firmware/sysapps tests/sysapps

build/fw/edgeweave-sys-host: tests/c/sys_host.c $(SYS_SRC) build/gen/sysapps_table.c build/rt_embed.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) $(LUA_OBJS) build/gen/board_metalio.h firmware/node_core/node_core.h $(wildcard firmware/ew_system/*.h)
	@mkdir -p build/fw
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -include firmware/idf/metalio/node_limits.h -DBOARD_HEADER='"board_metalio.h"' $(FW_INC) \
	  -Ifirmware/ew_system -Ifirmware/ew_font -Iruntime -Ideps/lua/src \
	  tests/c/sys_host.c $(SYS_SRC) build/gen/sysapps_table.c build/rt_embed.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) $(LUA_OBJS) -lm -lpthread -o $@

# 只帶 firmware/sysapps 的版本（和韌體正式版同一組 app）：出畫面截圖與回歸用，首頁清單裡沒有測試 app
build/gen/sysapps_table_shots.c: runtime/embed_apps.py contract/capabilities.toml hub/apphost.py $(SYSAPP_FILES)
	@mkdir -p build/gen
	$(PY) runtime/embed_apps.py $@ firmware/sysapps

build/fw/edgeweave-sys-host-shots: tests/c/sys_host.c $(SYS_SRC) build/gen/sysapps_table_shots.c build/rt_embed.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) $(LUA_OBJS) build/gen/board_metalio.h firmware/node_core/node_core.h $(wildcard firmware/ew_system/*.h)
	@mkdir -p build/fw
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -include firmware/idf/metalio/node_limits.h -DBOARD_HEADER='"board_metalio.h"' $(FW_INC) \
	  -Ifirmware/ew_system -Ifirmware/ew_font -Iruntime -Ideps/lua/src \
	  tests/c/sys_host.c $(SYS_SRC) build/gen/sysapps_table_shots.c build/rt_embed.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) $(LUA_OBJS) -lm -lpthread -o $@

E1002_BOARD = seeed-reterminal-e1002
E1002_DIR = firmware/idf/e1002/components/e1002_board

build/gen/board_e1002.h: boards/$(E1002_BOARD).toml firmware/tools/gen_board.py build/gen/contract_defs.py
	$(PY) firmware/tools/gen_board.py $(E1002_BOARD) $@

# E1002 的容量（接收緩衝、framebuffer、元素數）用 -include 帶板子自己的標頭覆寫預設值；韌體（ESP-IDF 專案）帶同一個檔案
E1002_LIMITS = firmware/idf/e1002/node_limits.h

build/fw/edgeweave-node-host-e1002: firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) build/gen/board_e1002.h firmware/node_core/node_core.h $(E1002_LIMITS)
	@mkdir -p build/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -include $(E1002_LIMITS) -DBOARD_HEADER='"board_e1002.h"' $(FW_INC) \
	  firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) -o $@

# 同一塊板子、沒覆寫容量（預設的 16 KB 接收緩衝）：驗核心對「打包後放不進接收緩衝的大螢幕」的存檔暫存區（framebuffer 後面多給的那一段）
build/fw/edgeweave-node-host-e1002-default-limits: firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) build/gen/board_e1002.h firmware/node_core/node_core.h
	@mkdir -p build/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -DNODE_FB_MAX=384000 -DBOARD_HEADER='"board_e1002.h"' $(FW_INC) \
	  firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) -o $@

# reTerminal E1002 板子層的純函式（色名→面板索引、4 bit 打包、SHT40、電池、按鍵狀態機）：沒有 ESP-IDF，編成 .so 給 tests/test_e1002_board.py
build/libe1002_logic.so: $(E1002_DIR)/e1002_logic.c $(E1002_DIR)/e1002_logic.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -I$(E1002_DIR) $< -o $@

# Metalio E-Ink 4 板子層的純函式（旋轉、觸控分類、電量、SSD1677 序列表、按鍵與觸控事件）：沒有 ESP-IDF，編成 .so 給 tests/test_metalio_board.py
METALIO_DIR = firmware/idf/metalio/components/metalio_board
build/libmetalio_logic.so: $(METALIO_DIR)/metalio_logic.c $(METALIO_DIR)/metalio_logic.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -I$(METALIO_DIR) $< -o $@

# 系統層的電源政策（firmware/ew_system/power_policy.c，可攜純函式）：編成 .so 給 tests/test_metalio_power.py；裝置上由 main/power_main.cpp 接硬體
build/libew_power.so: firmware/ew_system/power_policy.c firmware/ew_system/power_policy.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_system $< -o $@

# ---- ESP-IDF 韌體（要 ESP-IDF 工具鏈，慢，不在 make test 裡）：用假值建置，只證明編得過。真的值用 bin/weave device build epd154g。
firmware: all
	bin/weave device build epd154g --test-values
