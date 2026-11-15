PY ?= /usr/bin/python3
export PYTHONPATH := $(CURDIR)
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: all gen test clean shots-ai-quota

all: gen build/libweave_scene.so build/weave-rt build/libborrowlink_wire.so

gen:
	$(PY) contract/gen.py

# 完整輸出在 build/test.log；螢幕上只留最後幾行（失敗時是失敗的測試名與原因）
test: all
	@mkdir -p build
	@$(PY) -W ignore::ResourceWarning -m unittest discover -s tests -t . > build/test.log 2>&1; rc=$$?; \
	  if [ $$rc -ne 0 ]; then grep -E "^(ERROR|FAIL):" build/test.log | head -20; fi; tail -n 4 build/test.log; exit $$rc

# 重新產生 apps/ai-quota/shots/sim-*.png（節點讀回的畫面；情境見 tests/test_ai_quota.py）。sim-live.png 要真的 usage tool，不在這裡。
shots-ai-quota: all
	EDGEWEAVE_SHOTS=$(CURDIR)/apps/ai-quota/shots $(PY) -W ignore::ResourceWarning -m unittest tests.test_ai_quota

clean:
	rm -rf build out

# ---- 連線層：把 BorrowLink 的 wire.c 編成 .so，給測試用 ctypes 交叉比對
build/libborrowlink_wire.so: deps/borrowlink/src/wire.c deps/borrowlink/include/borrowlink/borrowlink.h
	@mkdir -p build
	$(CC) -std=c11 -Wall -Wextra -Werror -fPIC -shared -Ideps/borrowlink/include $< -o $@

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
RT_LUA = runtime/lua/weave.lua runtime/lua/layout.lua

build/lua/%.o: deps/lua/src/%.c
	@mkdir -p build/lua
	$(CC) -std=gnu99 -O2 -DLUA_USE_POSIX -c $< -o $@

build/rt_embed.c: runtime/embed.py $(RT_LUA)
	@mkdir -p build
	$(PY) runtime/embed.py $@ $(RT_LUA)

build/weave-rt: runtime/weave_rt.c runtime/wcbor.c runtime/wcbor.h build/rt_embed.c $(LUA_OBJS)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -Ideps/lua/src -Iruntime runtime/weave_rt.c runtime/wcbor.c build/rt_embed.c $(LUA_OBJS) -lm -o $@
