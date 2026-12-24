# The platform: Hub, CLI, workbench, vibe, board AI, plugin mechanism, example apps.
#
# The platform depends on the SDK (the submodule deps/edgeweave-sdk) and nothing else. `make` builds the SDK's runtime artifacts into ./build
# (generated files, the renderer, the runtime, the shared libraries: no C++ compiler needed); the test nodes (the Linux
# node of the SDK compiled for the board profiles in tests/fixtures/) stay for `make test`, with the SDK's rules (mk/fw.mk). Board packs and device products build their own artifacts.
# The checkout's own virtualenv when tools/outsider-venv.sh made one, else the
# system python3. Either way make and bin/weave use the same interpreter, with
# no activation step: the venv is picked up, never the other way round.
ifeq ($(wildcard $(CURDIR)/.venv/bin/python),)
PY ?= /usr/bin/python3
else
PY ?= $(CURDIR)/.venv/bin/python
endif
export PY
SDKDIR = deps/edgeweave-sdk
.DEFAULT_GOAL := all
BUILD := $(CURDIR)/build
export EDGEWEAVE_BUILD := $(BUILD)
export PYTHONPATH := $(CURDIR):$(CURDIR)/$(SDKDIR)
export PYTHONDONTWRITEBYTECODE := 1
include $(SDKDIR)/mk/fw.mk
SDKMAKE = $(MAKE) -s -C $(SDKDIR) BUILD=$(BUILD) PY=$(PY)

.PHONY: all sdk gen test clean firmware check-clean check-publish check-docs check-outsider-route check-deadcode-cross-repo FORCE

# ---- Test nodes: the SDK's Linux node (firmware/host) for the board profiles of tests/fixtures/ (copies of real profiles; the board packs own the originals)
FIX = $(CURDIR)/tests/fixtures
EPD154G = $(FIX)/boards/waveshare-esp32-s3-epaper-1.54g.toml
LCD349 = $(FIX)/boards/waveshare-esp32-s3-touch-lcd-3.49.toml
E1002 = $(FIX)/boards/seeed-reterminal-e1002.toml
$(eval $(call BOARD_HEADER,epd154g,$(EPD154G)))
$(eval $(call BOARD_HEADER,lcd349,$(LCD349)))
$(eval $(call BOARD_HEADER,e1002,$(E1002)))
$(eval $(call NODE_HOST,edgeweave-node-host,epd154g,))
$(eval $(call NODE_HOST,edgeweave-node-host-349,lcd349,))
# The capacities of the colour e-paper board override the defaults through -include (the board pack's idf/node_limits.h; the fixture is a copy)
$(eval $(call NODE_HOST,edgeweave-node-host-e1002,e1002,-include $(FIX)/node_limits_e1002.h))
$(BUILD)/fw/edgeweave-node-host-e1002: $(FIX)/node_limits_e1002.h
# The same board without the capacity override (the default 16 KB receive buffer)
$(eval $(call NODE_HOST,edgeweave-node-host-e1002-default-limits,e1002,-DNODE_FB_MAX=384000))

# A C test driver (the SDK's tests/c/node_local_test.c) for node_core's local entry points: a fake platform, no connection
$(BUILD)/fw/node-local-test: $(SDK)/tests/c/node_local_test.c $(SDK_FW_CORE_SRC) $(SDK_SCENE_SRC) $(SDK_FW_BL_SRC) $(BUILD)/gen/board_lcd349.h $(SDK)/firmware/node_core/node_core.h
	@mkdir -p $(BUILD)/fw
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -pedantic -DBOARD_HEADER='"board_lcd349.h"' $(SDK_FW_INC) \
	  $(SDK)/tests/c/node_local_test.c $(SDK_FW_CORE_SRC) $(SDK_SCENE_SRC) $(SDK_FW_BL_SRC) -o $@

TEST_NODES = $(BUILD)/fw/edgeweave-node-host $(BUILD)/fw/edgeweave-node-host-349 $(BUILD)/fw/edgeweave-node-host-e1002 $(BUILD)/fw/edgeweave-node-host-e1002-default-limits $(BUILD)/fw/node-local-test

all: sdk

# The SDK's artifacts (contract files, scene and runtime libraries, portable C tests): built by its own Makefile into ./build
sdk:
	@test -f $(SDKDIR)/Makefile || { echo "the SDK is missing: git submodule update --init --recursive"; exit 1; }
	$(SDKMAKE) all
gen:
	$(SDKMAKE) gen
FORCE:

# `make build/<file>` (tests/support.py asks for the artifacts by this name): the test nodes are this Makefile's, everything else is the SDK's
$(foreach t,$(patsubst $(BUILD)/%,%,$(TEST_NODES)),$(eval build/$(t): $(BUILD)/$(t)))
build/%: FORCE
	@$(SDKMAKE) $(BUILD)/$*

# The tests assert the zh-TW wording, so the suite pins the language (the command line otherwise follows the caller's LANG; tests that need English pin it themselves)
test: export EDGEWEAVE_LANG := zh-TW
# The full output goes to build/test.log; only the last lines stay on the screen (when a test fails: its name and the reason)
test: all $(TEST_NODES)
	@mkdir -p build
	@$(PY) -W ignore::ResourceWarning -m unittest discover -s tests -t . > build/test.log 2>&1; rc=$$?; \
	  if [ $$rc -ne 0 ]; then grep -E "^(ERROR|FAIL):" build/test.log | head -20; fi; tail -n 4 build/test.log; exit $$rc

# Cleanliness check: the platform repository must carry nothing of a personal setup (private addresses, secrets, words of the deny lists `clean_deny`, non-no-reply authors, non-public submodule urls, apps in examples/ that are not examples); the rules are in tools/check_clean.py
# A maintainer's machine adds `CHECK_CLEAN_ARGS=--require-private` (fail when no deny list is configured); before a push the maintainer also adds
# `--require-maintainer` (the committer must be the maintainer identity: outsiders, the hosting page's merge button and forks are never judged by it)
check-clean:
	@$(PY) tools/check_clean.py $(CHECK_CLEAN_ARGS)

# Pre-push check (needs the network and the private lists): submodule pins are on a public branch, unpublished commits pass check-clean's identity and deny rules
check-publish:
	@$(PY) tools/check_publish.py --require-private $(CHECK_PUBLISH_ARGS)

# Documentation check: every relative link in the Markdown documents resolves
check-docs:
	@$(PY) tools/check_doc_links.py

# Outsider route: the documents teach only commands that exist and link nowhere an outsider cannot open (needs the network)
check-outsider-route:
	@$(PY) tools/check_outsider_route.py

# Dead-code audit guard: before removing a public helper, grep the dependent repos next to this checkout
# (tools/check_deadcode_cross_repo.py); exits 1 while a dependent repo still references SYMBOL. Added after 7a59433
# deleted ewfont.parse_ewf on a platform-only zero-call verdict (a dependent repo's tests still called it).
check-deadcode-cross-repo:
	@test -n "$(SYMBOL)" || { echo "usage: make check-deadcode-cross-repo SYMBOL=<name>"; exit 1; }
	@$(PY) tools/check_deadcode_cross_repo.py $(SYMBOL) --dependent-root $(abspath ..)

clean:
	rm -rf build out

# ---- ESP-IDF firmware (needs the ESP-IDF toolchain; slow; not part of make test): built with fake values, only to prove that it compiles. Real values: bin/weave device build epd154g.
# The board packs are found through the `boards` setting (EDGEWEAVE_BOARDS).
firmware: all
	bin/weave device build epd154g --test-values
