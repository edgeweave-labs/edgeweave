PY ?= /usr/bin/python3
export PYTHONPATH := $(CURDIR)
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: all gen test clean

all: gen

gen:
	$(PY) contract/gen.py

test: gen
	$(PY) -m unittest discover -s tests -t . -v 2>&1 | tail -n 40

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
