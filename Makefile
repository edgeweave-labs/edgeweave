PY ?= /usr/bin/python3
export PYTHONPATH := $(CURDIR)
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: all gen test clean firmware check-clean check-docs

all: gen build/libew_font.so build/libweave_scene.so build/weave-rt build/libborrowlink_wire.so build/libmolt_logring.so build/libe1002_logic.so build/libmetalio_logic.so build/libew_power.so build/libew_swipe.so build/libmetalio_shell.so build/libew_latency.so build/libew_powerlog.so build/libew_panic.so build/libew_pivot.so build/libew_keyroute.so build/libnode_refresh.so build/fw/edgeweave-node-host build/fw/edgeweave-node-host-349 build/fw/edgeweave-node-host-e1002 build/fw/edgeweave-node-host-e1002-default-limits build/fw/node-local-test build/fw/node-clock-test build/fw/edgeweave-sys-host build/fw/edgeweave-sys-host-shots
gen:
	$(PY) contract/gen.py

# The full output goes to build/test.log; only the last lines stay on the screen (when a test fails: its name and the reason)
test: all
	@mkdir -p build
	@$(PY) -W ignore::ResourceWarning -m unittest discover -s tests -t . > build/test.log 2>&1; rc=$$?; \
	  if [ $$rc -ne 0 ]; then grep -E "^(ERROR|FAIL):" build/test.log | head -20; fi; tail -n 4 build/test.log; exit $$rc

# Cleanliness check: the platform repository must carry nothing of a personal setup (private addresses, secrets, words of the deny lists `clean_deny`, non-no-reply authors, non-public submodule urls, apps in examples/ that are not examples); the rules are in tools/check_clean.py
# A maintainer's machine adds `CHECK_CLEAN_ARGS=--require-private` (fail when no deny list is configured)
check-clean:
	@$(PY) tools/check_clean.py $(CHECK_CLEAN_ARGS)

# Documentation check: every relative link in the Markdown documents resolves
check-docs:
	@$(PY) tools/check_doc_links.py

clean:
	rm -rf build out

# ---- Transport: compile BorrowLink's wire.c into a .so so that tests can compare the Python and C encodings through ctypes
build/libborrowlink_wire.so: deps/borrowlink/src/wire.c deps/borrowlink/include/borrowlink/borrowlink.h
	@mkdir -p build
	$(CC) -std=c11 -Wall -Wextra -Werror -fPIC -shared -Ideps/borrowlink/include $< -o $@

# ---- The ring buffer of the remote log is in Molt (deps/molt/src/logring.c): compiled into a .so so that tests (ctypes) and the simulator's Python version can be compared one by one
MOLT_LOGRING = deps/molt/src/logring.c
build/libmolt_logring.so: $(MOLT_LOGRING) deps/molt/include/molt/logring.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ideps/molt/include $< -o $@

# ---- The decision of "do not refresh when nothing changed" and of partial refresh on e-paper (firmware/node_core/node_refresh.c, a pure function): the node core and the simulated device (sim/node.py through ctypes) use the same one
build/libnode_refresh.so: firmware/node_core/node_refresh.c firmware/node_core/node_refresh.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/node_core $< -o $@

# ---- Offline Chinese: parsing the bitmap font file, line breaking and rasterising (firmware/ew_font, portable C; the firmware and the tests here use the same source)
build/libew_font.so: firmware/ew_font/ew_font.c firmware/ew_font/ew_font.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_font $< -o $@

# ---- Scene (C): the same source is later compiled into the firmware; here it is compiled into a .so for Python and the simulator
SCENE_SRC = scene/weave_scene.c scene/font_data.c
build/libweave_scene.so: $(SCENE_SRC) scene/weave_scene.h build/gen/weave_contract.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Iscene -Ibuild/gen $(SCENE_SRC) -o $@

build/gen/weave_contract.h: contract/capabilities.toml contract/gen.py contract/types.py
	$(PY) contract/gen.py

# ---- App runner: Lua 5.4 (vendored) + the weave module
LUA_SRCS = $(wildcard deps/lua/src/*.c)
LUA_OBJS = $(patsubst deps/lua/src/%.c,build/lua/%.o,$(LUA_SRCS))
RT_LUA = $(sort $(wildcard runtime/lua/*.lua))

build/lua/%.o: deps/lua/src/%.c
	@mkdir -p build/lua
	$(CC) -std=gnu99 -O2 -DLUA_USE_POSIX -c $< -o $@

# The built-in Lua files are compiled (without debug info) at build time: the runtime never parses source text of its own libraries (runtime/embed.py, runtime/luastrip.c)
build/luastrip: runtime/luastrip.c $(LUA_OBJS)
	@mkdir -p build
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -Ideps/lua/src runtime/luastrip.c $(LUA_OBJS) -lm -o $@

build/rt_embed.c: runtime/embed.py build/luastrip $(RT_LUA)
	@mkdir -p build
	$(PY) runtime/embed.py $@ build/luastrip $(RT_LUA)

# The portable core rt_core.c + the Linux platform rt_linux.c (the device version is firmware/idf/common/ew_runtime)
build/weave-rt: runtime/rt_core.c runtime/rt_core.h runtime/rt_linux.c runtime/wcbor.c runtime/wcbor.h build/rt_embed.c $(LUA_OBJS)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -Ideps/lua/src -Iruntime runtime/rt_core.c runtime/rt_linux.c runtime/wcbor.c build/rt_embed.c $(LUA_OBJS) -lm -o $@

# ---- The Linux platform layer of the node firmware (firmware/host): the node core (firmware/node_core) + the scene + the C side of BorrowLink.
# Board data becomes a header generated from boards/*.toml (firmware/tools/gen_board.py); the host build here uses the e-paper board.
FW_BOARD = waveshare-esp32-s3-epaper-1.54g
BL = deps/borrowlink
FW_CORE_SRC = $(wildcard firmware/node_core/*.c)
# The platform layer (firmware/host) uses Molt's log ring buffer; node_core itself does not know Molt.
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

# A C test driver for node_core's local entry points (node_local_call / node_local_sample): a fake platform, no connection (tests/test_node_local.py)
build/fw/node-local-test: tests/c/node_local_test.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) build/gen/board_lcd349.h firmware/node_core/node_core.h
	@mkdir -p build/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -DBOARD_HEADER='"board_lcd349.h"' $(FW_INC) \
	  tests/c/node_local_test.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) -o $@

# A C test driver for sys.clock.now through node_core's local entry: uses the Metalio board profile (it declares sys.clock; the capacities come from its own node_limits.h) (tests/test_metalio_power.py)
build/gen/board_metalio.h: boards/metalio-e-ink4.toml firmware/tools/gen_board.py build/gen/contract_defs.py
	$(PY) firmware/tools/gen_board.py metalio-e-ink4 $@

build/fw/node-clock-test: tests/c/node_clock_test.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) build/gen/board_metalio.h firmware/node_core/node_core.h firmware/idf/metalio/node_limits.h
	@mkdir -p build/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -include firmware/idf/metalio/node_limits.h -DBOARD_HEADER='"board_metalio.h"' $(FW_INC) \
	  tests/c/node_clock_test.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) -o $@

# ---- The device-side system layer (firmware/ew_system) simulated on Linux: node_core (the Metalio board) + ew_system + rt_core + ew_font, the same source as the firmware (tests/test_ew_system.py)
METALIO_BOARD = metalio-e-ink4
SYSAPP_FILES = $(shell find firmware/sysapps tests/sysapps -type f \( -name '*.lua' -o -name '*.toml' -o -name '*.png' \) 2>/dev/null) tools/appicon.py
# The portable system layer (SDK: firmware/ew_system/*.c) plus this board's own shell data and screens (firmware/ew_system/metalio, see BOUNDARY.toml)
SYS_SRC = $(wildcard firmware/ew_system/*.c) $(wildcard firmware/ew_system/metalio/*.c) firmware/ew_font/ew_font.c runtime/rt_core.c runtime/wcbor.c

# System apps (firmware/sysapps) and the contract catalogue are embedded as C; the test apps (tests/sysapps) only go into this simulation, the firmware only carries them with the Kconfig option EW_SYS_TESTAPPS
build/gen/sysapps_table.c: runtime/embed_apps.py tools/embed_sysapps.py contract/capabilities.toml hub/apphost.py runtime/app_manifest.py hub/apppack.py $(SYSAPP_FILES)
	@mkdir -p build/gen
	$(PY) tools/embed_sysapps.py $@ firmware/sysapps tests/sysapps

build/fw/edgeweave-sys-host: tests/c/sys_host.c $(SYS_SRC) build/gen/sysapps_table.c build/rt_embed.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) $(LUA_OBJS) build/gen/board_metalio.h firmware/node_core/node_core.h $(wildcard firmware/ew_system/*.h) $(wildcard firmware/ew_system/metalio/*.h)
	@mkdir -p build/fw
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -include firmware/idf/metalio/node_limits.h -DBOARD_HEADER='"board_metalio.h"' $(FW_INC) \
	  -Ifirmware/ew_system -Ifirmware/ew_system/metalio -Ifirmware/ew_font -Iruntime -Ideps/lua/src \
	  tests/c/sys_host.c $(SYS_SRC) build/gen/sysapps_table.c build/rt_embed.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) $(LUA_OBJS) -lm -lpthread -o $@

# The variant with only firmware/sysapps (the same set of apps as the production firmware): for screenshots and regression, the home list has no test app
build/gen/sysapps_table_shots.c: runtime/embed_apps.py tools/embed_sysapps.py contract/capabilities.toml hub/apphost.py runtime/app_manifest.py hub/apppack.py $(SYSAPP_FILES)
	@mkdir -p build/gen
	$(PY) tools/embed_sysapps.py $@ firmware/sysapps

build/fw/edgeweave-sys-host-shots: tests/c/sys_host.c $(SYS_SRC) build/gen/sysapps_table_shots.c build/rt_embed.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) $(LUA_OBJS) build/gen/board_metalio.h firmware/node_core/node_core.h $(wildcard firmware/ew_system/*.h) $(wildcard firmware/ew_system/metalio/*.h)
	@mkdir -p build/fw
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -include firmware/idf/metalio/node_limits.h -DBOARD_HEADER='"board_metalio.h"' $(FW_INC) \
	  -Ifirmware/ew_system -Ifirmware/ew_system/metalio -Ifirmware/ew_font -Iruntime -Ideps/lua/src \
	  tests/c/sys_host.c $(SYS_SRC) build/gen/sysapps_table_shots.c build/rt_embed.c $(FW_CORE_SRC) $(SCENE_SRC) $(FW_BL_SRC) $(LUA_OBJS) -lm -lpthread -o $@

E1002_BOARD = seeed-reterminal-e1002
E1002_DIR = firmware/idf/e1002/components/e1002_board

build/gen/board_e1002.h: boards/$(E1002_BOARD).toml firmware/tools/gen_board.py build/gen/contract_defs.py
	$(PY) firmware/tools/gen_board.py $(E1002_BOARD) $@

# The capacities of the E1002 (receive buffer, framebuffer, number of elements) override the defaults with the board's own header through -include; the firmware (an ESP-IDF project) takes the same file
E1002_LIMITS = firmware/idf/e1002/node_limits.h

build/fw/edgeweave-node-host-e1002: firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) build/gen/board_e1002.h firmware/node_core/node_core.h $(E1002_LIMITS)
	@mkdir -p build/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -include $(E1002_LIMITS) -DBOARD_HEADER='"board_e1002.h"' $(FW_INC) \
	  firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) -o $@

# The same board without the capacity override (the default 16 KB receive buffer): checks the core's saved-scene staging area (the extra part after the framebuffer) for a large screen that does not fit the receive buffer once packed
build/fw/edgeweave-node-host-e1002-default-limits: firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) build/gen/board_e1002.h firmware/node_core/node_core.h
	@mkdir -p build/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -DNODE_FB_MAX=384000 -DBOARD_HEADER='"board_e1002.h"' $(FW_INC) \
	  firmware/host/host_node.c $(FW_CORE_SRC) $(FW_MOLT_SRC) $(SCENE_SRC) $(FW_BL_SRC) -o $@

# Pure functions of the reTerminal E1002 board layer (color name -> panel index, 4-bit packing, SHT40, battery, the key state machine): no ESP-IDF, compiled into a .so for tests/test_e1002_board.py
build/libe1002_logic.so: $(E1002_DIR)/e1002_logic.c $(E1002_DIR)/e1002_logic.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -I$(E1002_DIR) $< -o $@

# Pure functions of the Metalio E-Ink 4 board layer (rotation, touch classification, battery, the SSD1677 sequence tables, key and touch events): no ESP-IDF, compiled into a .so for tests/test_metalio_board.py
METALIO_DIR = firmware/idf/metalio/components/metalio_board
build/libmetalio_logic.so: $(METALIO_DIR)/metalio_logic.c $(METALIO_DIR)/metalio_logic.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -I$(METALIO_DIR) $< -o $@

# The power policy of the system layer (firmware/ew_system/power_policy.c, a portable pure function): compiled into a .so for tests/test_metalio_power.py; on the device main/power_main.cpp connects it to the hardware
build/libew_power.so: firmware/ew_system/power_policy.c firmware/ew_system/power_policy.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_system $< -o $@

# The data of the Metalio shell (firmware/ew_system/metalio/metalio_shell.c: keys, lock screen layout, power numbers): compiled into a .so so that the Metalio tests (ctypes) can hand it to the pure functions above
build/libmetalio_shell.so: firmware/ew_system/metalio/metalio_shell.c firmware/ew_system/metalio/metalio_shell.h firmware/ew_system/ew_shell.h firmware/ew_system/ew_swipe.h firmware/ew_system/power_policy.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_system -Ifirmware/ew_system/metalio $< -o $@

# The slide-to-unlock gesture of the standby page (firmware/ew_system/ew_swipe.c, a portable pure function): compiled into a .so for tests/test_ew_swipe.py; the system layer (ew_system.c) builds the same source
build/libew_swipe.so: firmware/ew_system/ew_swipe.c firmware/ew_system/ew_swipe.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_system $< -o $@

# The interaction latency histogram (firmware/ew_system/ew_latency.c, a portable pure function: buckets, take and commit): compiled into a .so for tests/test_ew_latency.py; the system layer builds the same source
build/libew_latency.so: firmware/ew_system/ew_latency.c firmware/ew_system/ew_latency.h build/gen/weave_contract.h firmware/node_core/node_core.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_system -Ifirmware/node_core -Iscene -Ibuild/gen -Ideps/borrowlink/include -Ideps/borrowlink/adapters/common $< -o $@

# The 24-hour power ledger (firmware/ew_system/powerlog.c, a portable pure function: hourly differences of the power record, the view, save and load): compiled into a .so for tests/test_ew_powerlog.py; the system layer builds the same source
build/libew_powerlog.so: firmware/ew_system/powerlog.c firmware/ew_system/powerlog.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_system $< -o $@

# The pivot panel swipe gesture of the home page (firmware/ew_system/ew_pivot.c, a portable pure function, next to ew_swipe): compiled into a .so for tests/test_ew_pivot.py; the system layer builds the same source
build/libew_pivot.so: firmware/ew_system/ew_pivot.c firmware/ew_system/ew_pivot.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_system $< -o $@

# The key routing of the system layer (firmware/ew_system/keyroute.c, a pure function of the shell's key description): compiled into a .so for tests/test_ew_shell.py, which routes keys of a device that is not the Metalio one
build/libew_keyroute.so: firmware/ew_system/keyroute.c firmware/ew_system/ew_system.h firmware/ew_system/ew_shell.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_system -Ifirmware/node_core -Ifirmware/ew_font -Iruntime -Iscene -Ibuild/gen -Ideps/borrowlink/include -Ideps/borrowlink/adapters/common $< -o $@

# The text of the last panic after a reboot (firmware/ew_system/panic_record.c, a portable pure function): compiled into a .so for tests/test_ew_panic.py; on the device main/panic_main.cpp feeds it the core dump summary
build/libew_panic.so: firmware/ew_system/panic_record.c firmware/ew_system/panic_record.h
	@mkdir -p build
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -fPIC -shared -Ifirmware/ew_system $< -o $@

# ---- ESP-IDF firmware (needs the ESP-IDF toolchain; slow; not part of make test): built with fake values, only to prove that it compiles. Real values: bin/weave device build epd154g.
firmware: all
	bin/weave device build epd154g --test-values
