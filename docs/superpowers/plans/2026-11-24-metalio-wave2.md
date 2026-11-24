# Metalio E-Ink 4 第二波（M2 裝置端 runtime、系統 app、M4 離線中文、基本電源、M7 OTA 演練工具、穩定度監看）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 先做到「一套完整、之後可以一步一步用 OTA 更新的系統」（owner 2026-11-24）：Metalio 開機進到裝置上自己跑的系統（小工具首頁、全部 App、設定、待機頁），斷線照常顯示中文；電源鍵長按關機（動態關機畫面）、按一下開機，閒置進 light sleep、觸控與按鍵叫醒後狀態還在；OTA 的四種情境（正常、壞映像被拒、開不起來自動退回、從 factory 救回）有映像、指令與清單可以上機演練；Hub 記得每個節點的重開機次數與異常原因，`weave device health` 一眼看出穩不穩。每一個任務合併後都是一個可以 OTA 推上真機、可以用的版本（v0.2.0 起）。

**Architecture:** 照 SPEC-METALIO §4 與 DESIGN 4.6 分層，這一波在 node_core 與板子層之上多一層**系統層**：

```
 firmware/sysapps/<id>/{app.toml,main.lua}（home、applist、settings、standby、about、notify）── 編進韌體映像，跟著韌體 OTA
 runtime/lua/*.lua（weave、layout…，唯一一份）── 編進韌體映像
            │
 runtime/rt_core.c（可攜核心：Lua 5.4 沙箱、weave 原語、上限）
    ├─ runtime/rt_linux.c（Linux 平台：stdin／stdout 行式訊息＝現在的 weave-rt）
    └─ firmware/idf/common/ew_runtime（ESP-IDF 平台：PSRAM heap、esp_timer）
            │
 firmware/ew_system/（可攜 C，系統層）：裝置端 app host（能力解析：本機→Hub→離線）、前景 app 管理（HOME 攔截）、
    按鍵路由、電源政策（純函式）、本機專用能力（raster.text、sys.apps、ui.widget、sys.settings、sys.notify 骨架）
 firmware/idf/common/ew_system_idf/（IDF 黏合：ui／net 兩個 task、NVS、sys 分區 FAT、SNTP）
            │ node_local_call／on_publish／scene_gate（node_core 新的本機入口，T2）
 firmware/node_core（不變的可攜核心）── ew_compat → Molt（OTA、救援、遠端 log）
 firmware/ew_font（可攜 C：點陣字型檔解析、斷行、點陣化；T3）
            │
 板子層 firmware/idf/metalio（驅動、分區；觸控改中斷、電源鍵、light sleep、PCF8563、VBUS；T4）
```

裝置上同時只有一個 Lua state（前景 app）。`ui` task 跑系統層與前景 app；`net` task 跑 `node_run_cycle`（連 Hub、斷了重連）；兩者經 node_core 的 `plat.lock／unlock` 互斥。Hub 那一側只多「記錄重開機」（T6）；裝置 app 向 Hub 借能力是 M3 的事，這一波解析器的遠端來源是骨架，一律回離線。

**Tech Stack:** ESP-IDF v5.5（`bin/weave device build metalio`）、C／C++、Lua 5.4（`deps/lua`，vendored）、Python 3.14 標準函式庫＋unittest、Pillow（只在主機端產生字型）。

**Spec:** `SPEC-METALIO.md`（§4 架構、§10 主控者決定、§11 owner 追加）、`DESIGN.md` 4.3／4.4／4.5／4.6 與 §3 的 ADR-0013 列、`docs/metalio-m0-bench.md`（不用 LVGL）、`firmware/idf/metalio/components/metalio_board/SOURCE.md`、介面設計稿（主控者本機 `…/scratchpad/metalio-ui/project/*.dc.html`）、原廠韌體 [CZ]（`…/scratchpad/metalio/src`，MIT，只讀）。

## 任務總表

| 任務 | 內容 | 依賴 | 平行組 | 版號（預定合併順序） |
| --- | --- | --- | --- | --- |
| T1 | weave_rt 拆成可攜核心＋Linux／ESP-IDF 平台；裝置端 runtime 進韌體、開機自我測試 | — | A | v0.2.0 |
| T2 | node_core 的本機入口：`node_local_call`、`on_publish`、`scene_gate`、`lock` | — | A | v0.2.1 |
| T3 | 離線中文：`ew_font`、字型產生工具、16／28 px＋大數字、LICENSE-font、ADR-0013 | — | A | v0.2.2 |
| T4 | 基本電源（一）：觸控改中斷、電源鍵（長按關機＝簡易畫面）、light sleep、VBUS、PCF8563＋SNTP、`sys.clock` | — | A | v0.2.3 |
| T5 | M7 OTA 演練工具：Molt `boot_factory`、`sys.firmware.rescue`、救援映像、演練映像、清單 | — | A | v0.2.4（＋factory 救援映像） |
| T6 | 穩定度監看：Hub 記錄 reset／boot／異常前的遠端 log、`weave device health` | — | A | 不出韌體（Hub／CLI 專屬，最先合併） |
| T7 | 系統層：裝置端 app host、前景 app 管理、按鍵路由、本機專用能力、`about` app、開機救援組合鍵 | T1、T2、T3、T5 | B | v0.2.5 |
| T8 | 系統 app：小工具首頁、全部 App、待機頁；`ui.widget`；通知中心與編輯首頁（骨架） | T7、T4 | C | v0.2.6 |
| T9 | 設定：系統設定（`sys.settings`）與 app.toml 宣告式 App 設定、`weave set` 同一份驗證 | T7 | C | v0.2.7 |
| T10 | 基本電源（二）：動態關機畫面（無 QR）、深睡、低電量關機 | T7、T4、T3 | C | v0.2.8 |

- **A 組 6 個任務同時開工**（各自 worktree）；B 組等 T1、T2、T3、T5 合併；C 組三個任務在 T7 合併後同時開工。
- 版號是預定的合併順序；實際誰先驗收過誰先合併，版號照合併順序遞補（主控者在合併時用 `--fw-version v0.2.N` 建置），任務內容不變。
- A 組有 5 個任務都要動 `firmware/idf/metalio/main/app_main.cpp`：**每個任務把自己的邏輯放進 `main/` 底下自己的新檔案，`app_main.cpp` 只加一行呼叫**，主控者依序合併、後合併的 rebase。T7 再把 `app_main` 的組裝搬進系統層。

## Global Constraints

**owner 的規矩（照抄）**
- **硬體銜接要「接一次就不用再改」的穩定度。原廠硬體行為逐項照抄，每一個偏差都記進 `SOURCE.md`。**
- **一件事一個主人：不准寫第二份 `weave.lua`；板子層不碰 OTA（DESIGN 4.6，由 `tests/test_firmware_layers.py` 守）。**
- **實作者是 sonnet agent，各自一個 worktree。「完成」＝ `make test` 全過、`bin/weave device build metalio` 建得起來。燒錄、OTA、讀序列埠只由主控者做。**
- **燒這塊板子要用 `--after watchdog_reset`；hard_reset 會停在下載模式（已在 `cli/device.py` 的 `reset_after` 修好）。**
- **每一版都要能以韌體 OTA 交付。每個任務都要留下一個能 OTA、能用的韌體，中途不能壞。**

**沿用第一波**
- 所有說明、註解、commit 訊息用繁體中文；commit 身分用 repo 設定（noreply 信箱），不加 Claude 署名，不 push，不合併進 main（主控者驗收後合併）。
- 寫手不跑 `weave device flash`、`esptool`、`weave device ota publish`，不開序列埠。做到 `make test` 全過＋`bin/weave device build metalio --test-values` 建得起來就停，回報主控者（映像大小、內部 RAM 預估、還沒在真機驗的事）。
- 測試用 `/usr/bin/python3 -m unittest`，沒有 pytest；暫存放 `/var/tmp` 並自己清掉。驗收指令不要寫 `python -I`。
- 板子事實只來自 [CZ]（`CloudZao/Metalio-E-INK4@d12f481`）與 [DEV]；引用 [CZ] 時寫檔名與行號。不從第三方 fork 推論。
- 任何電源路徑（關機、light sleep、深睡、低電量）都不准把 TCA9555 P0.0（USB_MUX_SEL）寫低。
- Wi-Fi 密碼、金鑰、IMEI、ICCID 不進 repo、不進 log。

**這一波新增**
- **裝置端和 Hub 端 app 同一種寫法**：不准新增只有裝置能用的 Lua API。裝置上新的東西一律是**能力**（寫進 `contract/capabilities.toml`，新種類＝`contract_version` 不變），Hub 那邊要嘛也有提供者、要嘛照常綁定得到。runtime 遇到不認識的方法回 `not_supported`，不當機。
- **系統 app 與字型編進韌體映像**（跟著韌體 OTA 一起更新、一起回滾）；不靠 USB 寫 `sys` 分區交付任何功能（見「與 spec 不一致的地方」1）。
- **大東西放 PSRAM**：Lua heap、framebuffer、小工具快照、字型以 flash mmap 讀（不複製進 RAM）。每個任務回報開機後 `heap_caps_get_free_size(MALLOC_CAP_INTERNAL)`；全部合併後內部 RAM 剩餘不得低於 60 KB（M0 的門檻）。
- **映像大小**：主映像 < `ota_0` 0x380000 且留 ≥ 256 KB 餘裕；救援映像 < `factory` 0x300000。每個任務回報 `build-info.json` 的大小。
- **分層守衛擴充**（T1、T2、T7 各自加，見各任務）：`runtime/rt_core.c` 不 include 任何平台標頭；`firmware/ew_system`、`firmware/ew_font` 不 include ESP-IDF／FreeRTOS／Molt；node_core 不認識 ew_system 與 Lua；板子層不認識 Lua 與 ew_system 內部。

## Review Focus

1. **Linux 的 weave-rt 行為完全不變**：拆核心之後，Hub 上所有 app 的測試（`tests/test_runtime*.py`、`test_apphost.py`、各 app 測試）原封不動通過；新增的「拆分前錄下的對照輸出」逐行相同。（T1）
2. **只有一份 weave.lua**：韌體的 CMake 直接從 `runtime/lua/` 嵌入，repo 裡找不到第二份副本或改寫版。（T1、T7）
3. **兩個 task 共用 node_core 的資料競爭**：`node_local_call` 與網路收到的 RPC 共用 `els／pool／out` 工作區，必須在同一把鎖底下；鎖不能在 `net_recv` 阻塞時被持有（否則 UI 會跟著網路卡住）。（T2、T7）
4. **HOME 和電源鍵永遠回得來**：前景 app 卡在長迴圈、爆記憶體、等一個永遠不回的 call 時，左鍵仍然在一輪事件的指令上限之內回到首頁；app 拿不到 `home` 鍵與電源鍵。（T7）
5. **開機時按著電源鍵不能被當成「長按關機」**：開機那一下的按住照原廠（`input/metalio_buttons.cc:67,115-121`）忽略到放開為止。（T4）
6. **light sleep 醒來不是重開機**：app 狀態、Lua 計時器、Hub 端的 boot 計數都不變；叫醒的那一下觸控被吃掉、不送給 app。（T4、T7）
7. **關機在 USB 供電時切不掉電**：脈衝 10 秒後還活著就改進深睡等電源鍵，不能永遠卡在脈衝迴圈讓機器看起來關了其實在跑。（T4、T10）
8. **演練映像不能被當正式版推出去**：`--drill` 才能公告，而且版號必須是 `drill-` 開頭；正式公告仍拒絕帶 `sdk_opts` 的映像。（T5）
9. **字型缺字不當機**：缺字畫方框並回報數量；Hub 與裝置的斷行在同一組測試向量下切在同一個位置。（T3、T7）
10. **light sleep 與 Hub 重連不被算成重開機**：`weave device health` 用 boot 序號算重開機，不用連線次數。（T6）

---

### Task 1: weave_rt 拆成可攜核心＋兩個平台；裝置端 runtime 進韌體（v0.2.0）

**Files:**
- Create: `runtime/rt_core.h`、`runtime/rt_core.c`（可攜核心：Lua state、沙箱、`P` 原語、`require`、上限；沒有任何檔案系統、stdin、poll、realpath、平台標頭）
- Create: `runtime/rt_linux.c`（現在 `weave_rt.c` 的 `main`、行式十六進位 I/O、`realpath` 沙箱 require 的檔案讀取）
- Delete: `runtime/weave_rt.c`（取代就刪舊，一件事一個主人）
- Modify: `Makefile`（`build/weave-rt` 改由 `rt_core.c＋rt_linux.c` 編；binary 名稱不變）
- Create: `firmware/idf/common/ew_runtime/{CMakeLists.txt,ew_runtime.c,include/ew_runtime.h}`（編 `deps/lua/src`（不含 `lua.c`、`luac.c`）、`runtime/rt_core.c`、`runtime/wcbor.c`；建置時用 `runtime/embed.py` 從 `runtime/lua/*.lua` 產生嵌入檔，不複製 Lua 檔）
- Create: `firmware/idf/metalio/main/rt_selftest.c`、Modify `main/Kconfig.projbuild`（`EW_RT_SELFTEST` 預設 y）、`main/app_main.cpp`（加一行呼叫）、`main/CMakeLists.txt`
- Test: `tests/test_runtime_core.py`（新）、`tests/data/rt_golden/`（拆分前錄的對照）、`tests/test_firmware_layers.py`（加守衛）

**Interfaces:**
- Produces（`runtime/rt_core.h`，T7 與之後的板子都用它）：
  - `typedef struct { void *ctx; double (*now)(void *ctx); int (*send)(void *ctx, const uint8_t *cbor, size_t n); int (*load)(void *ctx, const char *relpath, const char **buf, size_t *len, const char **why); void (*unload)(void *ctx, const char *buf); void *(*raw_alloc)(void *ctx, void *ptr, size_t n); } rt_platform;`（`load` 讀 app 目錄裡的檔案，`main.lua` 也走它；`raw_alloc` 是底層配置器，裝置版配 PSRAM）
  - `typedef struct { size_t mem_limit; uint64_t instr_limit; double time_limit_s; } rt_limits;`（任一為 0＝不限；計數 hook 每 1000 條指令檢查一次）
  - `rt *rt_new(const rt_platform *p, const rt_limits *lim, int virtual_clock);`、`int rt_deliver(rt *r, const uint8_t *cbor, size_t n);`、`void rt_tick(rt *r);`、`int rt_timeout_ms(rt *r);`、`int rt_quit_requested(const rt *r);`、`void rt_request_abort(rt *r);`（任何 task 都可呼叫：下一次計數 hook 就丟錯結束這一輪，給 HOME 用）、`void rt_stats_get(const rt *r, rt_stats *out);`（`mem_used`、`mem_peak`、`instr_last_turn`、`limit_hits`）、`void rt_free(rt *r);`
  - 所有狀態在 `rt` 結構裡（沒有檔案層級的可變 static），可以同時有多個實例。
- Produces（`ew_runtime.h`）：`rt *ew_runtime_new(const ew_rt_app_source *src, size_t heap_limit, uint64_t instr_limit);`（heap 從 `heap_caps_malloc(MALLOC_CAP_SPIRAM)` 配）、`int ew_runtime_selftest(void);`
- `weave-rt` 加選項 `--instr-limit N`、`--mem-limit BYTES`；預設值與現在相同（64 MB、CPU 時間 2 秒、指令不限）。
- **主控者決定**：
  - Lua 整數與浮點維持預設（64 位元整數、double），不開 `LUA_32BITS`——一行理由：和 Hub 跑出完全相同的數值結果比 S3 上的浮點速度重要。
  - 裝置預設上限：每個 app heap 2 MB（PSRAM）、系統允許的最大值 4 MB、每輪事件 2,000 萬條指令——一行理由：SPEC §4.1-5 的 2 MB；指令數用自我測試量出的每秒指令數校正（目標約 2 秒，對齊 Hub 的 2 秒），量完寫進回報與 `rt_selftest.c` 的註解。
  - Linux 平台照舊用 CPU 時間上限，裝置平台用指令數上限（核心兩種都支援）——一行理由：Linux 的行為一點都不能變；裝置沒有可靠的每 task CPU 時間。

- [ ] **Step 1: 錄對照輸出**（還沒改程式之前）：寫 `tests/data/rt_golden/make_golden.py`，用現在的 `build/weave-rt` 跑三個情境（`apps/layout-demo` 的 init＋兩則 data、一個睡眠＋`--virtual-clock` 的 advance、一個 require 子模組的 app），把 stdout 原樣存成 `*.out`。
- [ ] **Step 2: 寫失敗的測試** `tests/test_runtime_core.py`：
  - `test_linux_output_identical_to_golden`：三個情境的輸出與 `*.out` 逐行相同。
  - `test_instr_limit_stops_loop_and_runtime_survives`：`--instr-limit 1000000` 跑 `while true do end` 的回呼 → 收到一則 `op=error`、訊息含「指令」；之後送 `quit` 程式正常結束（exit 0）。
  - `test_mem_limit_stops_bomb`：`--mem-limit 1048576`，app 不斷長大一張表 → `op=error` 含「記憶體」，不 segfault，之後還能處理下一則訊息。
  - `test_core_is_portable`：`rt_core.c` 不出現 `#include <stdio.h>`、`<poll.h>`、`<unistd.h>`、`realpath`、`fopen`、`esp_`、`freertos`。
  - `test_core_has_no_mutable_file_statics`：`rt_core.c` 沒有檔案層級、非 `const` 的 `static` 變數（正規式守衛）。
  - `test_only_one_weave_lua`：repo 裡（排除 `build/`、`deps/`）名叫 `weave.lua` 的檔案只有 `runtime/lua/weave.lua`；`ew_runtime/CMakeLists.txt` 以路徑引用 `runtime/lua/`。
  - `tests/test_firmware_layers.py` 加 `test_runtime_core_has_no_platform_code`（同上）與 `test_board_layer_does_not_know_lua`（`firmware/idf/metalio/components/` 不出現 `lua_`、`rt_`）。
- [ ] **Step 3: 跑確認失敗**：`make build/weave-rt && /usr/bin/python3 -m unittest tests.test_runtime_core -v` → FAIL。
- [ ] **Step 4: 拆核心**：把沙箱、`limited_alloc`、budget hook、`P` 原語、`sandbox_require`、`run_embedded` 搬進 `rt_core.c`，全域變數改進 `rt` 結構；`rt_linux.c` 只剩 `main`、行式 I/O、檔案讀取。
- [ ] **Step 5: ESP-IDF 元件** `ew_runtime`，自我測試 `rt_selftest.c`：開機時跑四段嵌入的小 Lua（協程＋`weave.sleep(0)`、算術、無窮迴圈、爆記憶體），印 `rt selftest ok instr_per_s=… heap_peak=… loop_stopped=1 bomb_stopped=1 internal_free=…`；失敗只記 log，不影響開機。
- [ ] **Step 6: 全套**：`make test` → OK；`bin/weave device build metalio --test-values` → 成功，回報映像大小與增加量。
- [ ] **Step 7: Commit** `runtime：weave_rt 拆成可攜核心與 Linux／ESP-IDF 平台，裝置端 runtime 進韌體`

**主控者真機驗收**：v0.1.1→v0.2.0 OTA、mark_valid；`weave device log` 看到 `rt selftest ok`，記下 `instr_per_s`（校正 2,000 萬條指令的預設）；內部 RAM 剩餘。
**owner 在裝置上看到**：畫面和 v0.1.1 一樣（測試圖）；這版證明 Lua 跑在機器上、跑錯也不會讓整台掛掉。

---

### Task 2: node_core 的本機入口（v0.2.1）

**Files:**
- Modify: `firmware/node_core/node_core.{h,c}`
- Modify: `firmware/host/host_node.c`（實作新 hook，給測試用）
- Create: `tests/c/node_local_test.c`（C 測試驅動：fake platform＋node_core，跑情境、印 JSON）、Modify `Makefile`（`build/fw/node-local-test`）
- Create: `firmware/idf/metalio/main/core_lock.c`（FreeRTOS mutex 實作 `lock／unlock`）、`app_main.cpp` 加一行
- Test: `tests/test_node_local.py`（新）、`tests/test_firmware_layers.py`

**Interfaces:**
- Produces（node_core.h）：
  - `int node_local_call(node *n, const char *cap_id, const char *method, const uint8_t *args, size_t args_len, uint8_t *out, size_t out_cap, size_t *out_len);`——和網路 RPC 走同一個 `dispatch_rpc`，`out` 是回覆的 `result` CBOR map（形狀和遠端回覆完全一樣，含 `ok`、`error`）。不需要連線。不認識的能力或方法回 `{ok=false, error="not_supported: …"}`。
  - `display.scene.show` 經本機呼叫時**當場**渲染並上屏（照 `node_refresh_decide` 決定整頁／局部），不等一輪結束。
  - `plat.lock(ctx)`／`plat.unlock(ctx)`（可為 NULL）：node_core 在處理一則收到的訊息、發布、`node_local_call` 全程持鎖；`net_recv` 等待期間不持鎖。
  - `plat.on_publish(ctx, cap_id, data_name, cbor, len)`（可為 NULL）：node_core 每發布一個數據點（連線中）就同時交給它；`int node_local_sample(node *n);` 讓沒有連線時也能取一次感測器（電量）並經 `on_publish` 交出。
  - `plat.scene_gate(ctx, origin)`（可為 NULL＝一律畫）：`origin` 是 `NODE_ORIGIN_REMOTE`／`NODE_ORIGIN_LOCAL`；回 `NODE_GATE_STASH` 時 node_core 照常驗證場景、回覆成功，但不渲染，改呼叫 `plat.scene_stash(ctx, cbor, len)` 交出原始場景（SPEC §4.1-2：不是前景的遠端 app「照收照回成功但不畫」）。
- **主控者決定**：本機 show 當場上屏，不走「一輪結束才刷」——一行理由：互動型裝置要「點了馬上有反應」（SPEC §4.1-9），延後只會讓 UI 卡一輪。

- [ ] **Step 1: 寫失敗的測試** `tests/test_node_local.py`（經 `build/fw/node-local-test`）：
  - `test_local_show_matches_remote_show`：同一份場景一次經網路 RPC、一次經 `node_local_call` → framebuffer 的 sha256 相同、回覆 map 相同。
  - `test_local_call_works_without_any_connection`：`net_connect` 一律失敗的平台上，`display.scene.show`、`sense.battery` 的本機呼叫照常成功。
  - `test_unknown_method_is_not_supported_not_crash`：`display.scene.frobnicate` → `ok=false`、`error` 以 `not_supported` 開頭。
  - `test_scene_gate_stash_keeps_framebuffer`：gate 回 STASH 時遠端 show 回 `ok=true`、framebuffer 不變、`scene_stash` 收到的位元組等於送來的場景。
  - `test_on_publish_sees_battery_and_touch`：連線中的觸控與電量發布、離線時 `node_local_sample` 的電量，都經 `on_publish` 交出且 CBOR 相同。
  - `test_lock_is_balanced_and_not_held_in_recv`：fake 鎖計數在每個情境結束時歸零；`net_recv` 被呼叫時鎖不在持有中。
  - 分層：`test_node_core_does_not_know_the_system_layer`（node_core 不出現 `ew_system`、`lua_`、`rt_`）。
- [ ] **Step 2: 跑確認失敗**；**Step 3: 實作**；**Step 4: 跑確認通過**。
- [ ] **Step 5: Metalio 接上鎖**（只有鎖，其他 hook 留 NULL，行為不變）。`make test`、`bin/weave device build metalio --test-values`。
- [ ] **Step 6: Commit** `node_core：本機呼叫、本機發布、場景暫存閘門與鎖（給裝置端 runtime 用）`

**主控者真機驗收**：v0.2.0→v0.2.1 OTA；Hub 端照常（`weave shot`、觸控事件、電量）；30 分鐘內 log 沒有逾時。
**owner 在裝置上看到**：沒有變化（底層準備）。

---

### Task 3: 離線中文——`ew_font`、字型、LICENSE-font、ADR-0013（v0.2.2）

**Files:**
- Create: `firmware/ew_font/{ew_font.h,ew_font.c}`（可攜 C：字型檔解析、查字、斷行、點陣化成 1 bpp；不配置 heap，caller 給緩衝）
- Create: `tools/ewfont.py`（主機端產生字型檔；取代 `tools/m0_font_subset.py`——刪掉舊工具，`m0_bench.c` 改讀新格式）
- Create: `firmware/fonts/README.md`（字集、字級、產生指令、sha256）、`firmware/fonts/LICENSE-font`（SIL OFL 1.1 全文＋Noto Sans CJK 的著作權行）；產生的 `*.ewf` 不進 git（建置時由 `tools/ewfont.py` 產生到建置目錄，CMake 依賴它）
- Create: `firmware/idf/metalio/main/font_card.c`（開機測試圖加一行中文）、Modify `main/CMakeLists.txt`（`target_add_binary_data` 嵌入 `.ewf`）、`app_main.cpp` 一行
- Modify: `sim/raster.py`（斷行抽成純函式 `wrap_lines(text, advance, max_width)`，行為不變）
- Modify: `DESIGN.md`（§3 的 ADR-0013 列改成「由 `raster.text` 能力點陣化，提供者可以是 host 或裝置；裝置的備用字型編進韌體映像」）、`SPEC-METALIO.md` §4.1-6（同步「備用字型編進韌體映像，不放 sys 分區」與理由）
- Modify: `Makefile`（`build/libew_font.so`）
- Test: `tests/test_ew_font.py`（新）、`tests/data/raster_wrap_vectors.json`（新，兩邊共用）、`tests/test_metalio_m0.py`（改用新工具）

**Interfaces:**
- 字型檔格式 `EWF1`（小端序）：檔頭（magic、版本、px、ascent、descent、字數）、依碼點排序的字表（碼點 u32、點陣偏移 u32、advance u8、w u8、h u8、x_off i8、y_off i8）、點陣區（1 bpp、每列補齊到整個位元組）。
- Produces（ew_font.h）：
  - `int ew_font_open(ew_font *f, const uint8_t *data, size_t len);`（驗 magic 與邊界，壞檔回錯誤碼，不讀越界）
  - `typedef struct { const ew_font *const *fonts; unsigned n; } ew_font_set;`（依 px 由小到大）；`const ew_font *ew_font_pick(const ew_font_set *s, int px);`（取最接近的字級，平手取小的）
  - `int ew_text_measure(const ew_font *f, const char *utf8, size_t len, int max_width, ew_text_layout *out);`（斷行規則與 `sim/raster.py` 的 `wrap_lines` 相同：逐字放、放不下時在最後一個空白斷，沒有空白就在這個字斷；`\n` 強制換行）
  - `int ew_text_render(const ew_font *f, const char *utf8, size_t len, int max_width, uint8_t *bits, size_t cap, int *w, int *h, int *missing);`（缺字畫一個方框、`missing` 計數；`bits` 放不下回 `EW_FONT_E_TOO_LARGE`，不寫越界）
  - 字型來源介面 `ew_font_source`（陣列，依序找）：這一波只有「韌體內嵌」一個來源；SD 卡 `/system/fonts/` 的來源只留介面（M3／之後），不實作。
- **主控者決定**：
  - 字集＝Big5 第一字面（常用字區，5,401 字）＋ASCII＋全形標點＋`firmware/sysapps/` 原始碼裡出現的所有字（工具掃描）——一行理由：主機上不用另找字表、涵蓋日常繁中，而且系統畫面用到的字保證都有。
  - 兩個字級：**16 px**（內文、清單）與 **28 px**（標題、大選項），另加一組**只有數字與 `:／.%-` 的 96 px**（待機頁時鐘、關機畫面的大字）——一行理由：設計稿內文 13–18 px、標題 26–30 px、待機時鐘是大數字；兩個 CJK 字級最省 flash。
  - 字重用 Noto Sans CJK TC **Bold**（OFL 1.1）——一行理由：Hub 的 `raster.text` 第一順位也是 Bold，裝置與 Hub 的字看起來一樣；1 bpp 小字粗體在墨水屏上比較清楚。
  - 備用字型**編進韌體映像**（flash rodata、mmap 讀、零 RAM），不放 `sys` 分區——理由見「與 spec 不一致的地方」1。預估 16 px 約 180 KB＋28 px 約 630 KB＋大數字約 30 KB；建置後主映像若超過 3.25 MB，28 px 改成只收 3,000 字（依 Big5 順序），回報主控者。
  - 不在這一波加避頭點——一行理由：Hub 的 `raster.text` 沒有避頭點，先求兩邊切行一致；之後兩邊同一個任務一起加。

- [ ] **Step 1: 寫失敗的測試** `tests/test_ew_font.py`（ctypes 載 `build/libew_font.so`，字型用 `tools/ewfont.py` 在 `/var/tmp` 產生一份小的測試字型）：
  - `test_open_rejects_truncated_and_bad_magic`：截斷的檔、錯的 magic、字表偏移指出檔外 → 錯誤碼，不當機（ASan 組態下跑一次）。
  - `test_glyph_bits_match_pillow`：抽 50 個字，`ew_text_render` 的點陣與 Pillow 用同一個字型同一個 px 畫出來的 1 bpp 位元相同。
  - `test_wrap_vectors_shared_with_hub`：`tests/data/raster_wrap_vectors.json`（≥ 20 筆：純中文、中英混合、空白斷行、`\n`、單字比 max_width 寬）用固定的 advance 表，C 的斷行位置與 `sim.raster.wrap_lines` 完全相同。
  - `test_missing_glyph_draws_box_and_counts`：字型裡沒有的字（例如 U+20000）→ 回成功、`missing=1`、那一格是方框。
  - `test_too_large_never_writes_past_cap`：緩衝尾端放哨兵位元組，`bits` 放不下時回 `TOO_LARGE`、哨兵不變。
  - `test_pick_nearest_px`：字級 {16, 28}：px 20→16、22→16（平手取小）、23→28、100→28。
  - `test_charset_covers_sysapps`：工具輸出的字集包含 `firmware/sysapps/**/*.lua`、`app.toml` 裡的每一個字（T3 時目錄還沒有就跳過，T7 起生效）。
  - `test_license_and_design_updated`：`firmware/fonts/LICENSE-font` 含 `SIL OPEN FONT LICENSE Version 1.1`；`DESIGN.md` 的 ADR-0013 列含「提供者可以是 host 或裝置」。
- [ ] **Step 2: 跑確認失敗**；**Step 3: 寫工具與 `ew_font`**；**Step 4: 跑確認通過**。
- [ ] **Step 5: 開機測試圖加一行**「中文離線顯示 16px」與一行 28 px「EdgeWeave 系統」、一組 96 px 數字「12:34」，由 `ew_font` 直接點陣化成 mask 元素交給場景渲染器。
- [ ] **Step 6: 文件**：`DESIGN.md` ADR-0013 列、`SPEC-METALIO.md` §4.1-6 的一句修正、`firmware/fonts/README.md`。
- [ ] **Step 7: 全套與建置**：`make test`、`bin/weave device build metalio --test-values`；回報映像大小。
- [ ] **Step 8: Commit** `metalio：離線中文字型（16／28 px＋大數字，編進韌體）、ew_font、ADR-0013 修正`

**主控者真機驗收**：OTA 到 v0.2.2；**拔掉 Wi-Fi（或關 AP）後重開機**，測試圖的中文三行照常顯示；看字的清晰度與粗細，拍照給 owner。
**owner 在裝置上看到**：開機測試圖多了中文與大數字，離線也有。

---

### Task 4: 基本電源（一）——觸控中斷、電源鍵、light sleep、VBUS、時鐘（v0.2.3）

**Files:**
- Modify（板子層）：`components/metalio_board/board_touch.cpp`（GPIO1 中斷）、`board_keys.cpp`（電源鍵 GPIO3）、`board_power.cpp`（關機序列、light sleep 準備與恢復）、`charger.cpp`（`vbus_present()` 讀 REG 0x1E、`vreg_suspend_for_sleep／resume`）、新 `board_rtc.cpp`（PCF8563）、`include/board_power.hpp` 等、`SOURCE.md`（新偏差逐條）
- Create: `firmware/ew_system/power_policy.{h,c}`（可攜純函式：閒置→待機→light sleep→（T10 的）深睡的決定；ew_system 目錄的第一個檔案）
- Create: `firmware/idf/metalio/main/power_main.c`（把板子層與政策接起來的迴圈；`app_main.cpp` 一行）、`main/clock_main.c`（SNTP＋RTC）
- Modify: `contract/capabilities.toml`（新增能力 `sys.clock`）、`boards/metalio-e-ink4.toml`（宣告 `clock`）、`firmware/node_core/node_core.c`（`sys.clock.now` 經 `plat.clock_now` hook）、`sim/`（Hub 端 `sys.clock` 提供者，讓 Hub app 用同一個能力）
- Modify: `Makefile`（`build/libew_power.so`）
- Test: `tests/test_metalio_power.py`（新）、`tests/test_metalio_board.py`（守衛）、`tests/test_contract.py`（新能力）

**Interfaces:**
- 板子層對上（`board_power.hpp`、`board_keys.hpp`，之後不改）：
  - `bool board::power_key_down();`、按鍵事件多一顆系統鍵 `KEY_POWER`（只交給系統，不交給 node_core）：短按 `click`、按住 **3000 ms** 發 `long`（[CZ] `power_policy.h:23 kPowerLongPressMs`），按住到達就發、不等放開（[CZ] `power_policy_standby_lp.cc:48-63`）；**開機時已經按著就忽略到放開，放開那一下也不算**（[CZ] `input/metalio_buttons.cc:67,115-121`）。
  - `[[noreturn]] void board::power_off_now();`：照 [CZ] `power_hw.cc:342-384`：PA 關 → MAIN_PWR 保持高 → SCREEN_SOCKET_PWR 高 → 觸控睡（寫 `0xA5=0x03`，[CZ] `metalio_touch.c:124-125`）→（畫面由呼叫者先畫好）→ PWR_KEY_PULSE 高 100 ms／低 100 ms 反覆。**偏差**：反覆 10 秒還活著（USB 供電切不掉）就停脈衝、只留 GPIO3 低電位喚醒進深睡（醒來＝開機）。
  - `int board::light_sleep(uint32_t wake_mask, uint32_t timer_s, uint32_t *woke_by);`：準備照 [CZ] `power_hw.cc:402-456` 與 `standby_lp.cc:386-443`（面板進睡、`gpio_hold_en(EPD_RST)` 高、`cx25601n_vreg_suspend_for_sleep`、UART 送完）；喚醒來源 GPIO3（電源）、GPIO1（觸控 INT）、GPIO2（TCA9555 INT：音量鍵）、GPIO0（側上鍵）低電位＋計時器；醒來後放開 hold、恢復充電任務、讀一次 TCA9555 輸入清掉 INT。**偏差**：原廠只用 GPIO3＋計時器叫醒、睡前讓觸控晶片睡（`0xA5=0x03`）；我們觸控不睡（它是喚醒來源）、多三個喚醒腳、MAIN_PWR 不關（原廠待機會關，[CZ] `QueueMainRailForModeLocked`）。
  - `bool board::usb_present();`：CX25601N REG `0x1E` bits[2:0]（VBUS_STAT）≠ 0（[CZ] `cx25601n.cc:724-741`）。
  - 觸控：GPIO1 下降沿中斷 → 通知觸控 task → 讀暫存器 `0x02` 5 byte；手指還在（點數 > 0）就照原廠每 10 ms 讀一次直到放開，再回去等中斷。**偏差**：原廠是每 10 ms 輪詢（[CZ] `lv_adapter_display.cc:194,458-468`），沒有中斷（見「與 spec 不一致的地方」3）。
  - `int board::rtc_get(struct tm *); int board::rtc_set(const struct tm *);`（PCF8563 0x51；開機把 RTC 時間設進系統時間，照 [CZ] 的做法）
- 系統層（`power_policy.h`，T10 擴充深睡）：`ew_power_decision ew_power_next(const ew_power_input *in);`，輸入：閒置毫秒、`on_usb`、待機分鐘（預設 3）、OTA 進行中、前景 app 要求保持清醒；輸出：`STAY`、`ENTER_STANDBY`（顯示待機畫面）、`LIGHT_SLEEP(timer_s)`。規則：OTA 進行中一律 STAY；USB 接著時只進待機畫面、**不進 light sleep**；電池時待機後進 light sleep，計時器每 10 分鐘醒一次（待機頁的時鐘，設計稿「時間每 10 分鐘更新一次」）。電源鍵短按＝立刻進待機（照 [CZ] `boot_key_handler.cc:176`）。
- 新能力 `sys.clock`（契約新種類，`contract_version` 不變）：方法 `now` → `{ epoch = "int", tz_offset_min = "int", y, mo, d, h, mi, s, wday = "int", source = "text" }`（source：`rtc`／`sntp`／`none`）；Hub 端也提供（用主機時間），app 寫法兩邊一樣。
- **主控者決定**：
  - USB 接著時不進 light sleep（只換待機畫面）——一行理由：light sleep 會讓內建 USB-Serial/JTAG 斷線，插著 USB 時省電沒有意義，主控者也需要序列埠。
  - light sleep 前停 Wi-Fi、醒來重連（原廠 `PauseForLp／ResumeFromLp` 同樣做法），Hub 那邊會看到節點下線又上線——一行理由：照原廠；不用 Wi-Fi 省電模式維持連線，那要等功耗自動優化那一波量過再說。
  - 時區固定 UTC+8（之後由系統設定改）、SNTP 伺服器 `time.google.com`、`pool.ntp.org`——一行理由：owner 在台灣；兩個公開伺服器擇一可用就好。
  - 電源鍵長按關機這一版先畫簡易關機畫面（內建 ASCII 字級的 `POWER OFF`＋電量），T10 換成動態關機畫面——一行理由：這一版沒有系統層與按鍵說明，還是要能安全關機。

- [ ] **Step 1: 寫失敗的測試** `tests/test_metalio_power.py`：
  - 純函式（`build/libew_power.so`）：`test_idle_enters_standby_after_n_minutes`、`test_usb_never_light_sleeps`、`test_ota_blocks_sleep`、`test_power_click_enters_standby_now`、`test_standby_timer_is_ten_minutes`。
  - 原始碼守衛：`test_power_off_sequence_matches_factory`（`power_off_now` 裡 PA 關在脈衝之前、脈衝半週期 100 ms、迴圈內有 10 秒的 USB 退路、整個函式不出現對 P0.0 寫低）；`test_light_sleep_wake_sources`（`gpio_wakeup_enable` 出現 GPIO 3、1、2、0 且是低電位、有 `esp_sleep_enable_timer_wakeup`、EPD_RST 有 `gpio_hold_en`／`gpio_hold_dis` 成對）；`test_touch_uses_falling_edge_isr`（`GPIO_INTR_NEGEDGE`＋`gpio_isr_handler_add` on GPIO1、沒有固定 10 ms 的無條件輪詢迴圈）；`test_power_key_ignores_press_held_at_boot`；`test_power_key_never_reaches_node_core`（`p_key` 不會回傳電源鍵）；`test_vbus_reads_reg_0x1e`；`test_source_md_lists_new_deviations`（SOURCE.md 有觸控中斷、喚醒來源、MAIN_PWR 不關、USB 退路、RTC 這幾條，各有「原廠怎麼做／我們改成什麼／為什麼」）。
  - 契約：`tests/test_contract.py` 加 `sys.clock`；Hub 端提供者回傳欄位齊全。
- [ ] **Step 2: 跑確認失敗**；**Step 3: 板子層**；**Step 4: 政策與 `power_main.c`／`clock_main.c`**；**Step 5: 跑確認通過**。
- [ ] **Step 6: 全套與建置**；回報映像大小、內部 RAM。
- [ ] **Step 7: Commit** `metalio：觸控改中斷、電源鍵長按關機、閒置 light sleep、VBUS、RTC 與 sys.clock`

**主控者真機驗收**：OTA 到 v0.2.3；（電池）閒置 3 分鐘 → log 有 `light sleep enter`；分別用觸控、音量鍵、側上鍵、電源鍵叫醒 → 不重開機（`weave device health` 的 boot 不變）、Hub 重新連上；電源鍵按住 3 秒 → `POWER OFF` 畫面、斷電；再按電源鍵 → 開機且**沒有**被當成長按又關掉；插 USB 時長按關機 → 10 秒後進深睡，按電源鍵醒來；SNTP 對時後拔網路重開機，`sys.clock` 仍是對的（RTC）。「上機要確認」1–6、9、10 在這一步做。
**owner 在裝置上看到**：放著不動會睡、碰一下就醒；長按電源鍵會關機，按一下會開機。

---

### Task 5: M7 OTA 演練工具（v0.2.4＋factory 救援映像）

**Files:**
- Molt（另一個 repo `~/Projects/edgeweave-molt`，獨立 commit）：`include/molt/ota.hpp`、`src/ota.cpp` 加 `ota::boot_factory()`；純判斷 `ota::judge_boot_factory(has_factory, running_is_factory)` 進 host 測試；README 補一段；edgeweave 只更新 `deps/molt` 子模組指標。
- Modify: `firmware/idf/common/ew_compat/ew_compat.cpp`（hook `ota_boot_factory` → `ota::boot_factory()`，一行對應）、`firmware/node_core/node_core.{h,c}`（`plat.ota_boot_factory`；`sys.firmware.rescue` 方法：先回覆再切 factory 重開）、`contract/capabilities.toml`（`sys.firmware.rescue`，新方法，`contract_version` 不變）
- Create: `firmware/idf/metalio/main/rescue_main.c`、Modify `main/Kconfig.projbuild`（`EW_RESCUE_IMAGE`、`EW_DRILL_PANIC_AT_BOOT`）、`main/CMakeLists.txt`（救援映像不編 ew_runtime、字型、系統層）
- Modify: `cli/device.py`（`build --rescue`：救援映像建置、`build-info.json` 標 `role: rescue`、大小 < 0x300000；`ota publish --drill`；`device rescue <節點>`；metalio 的 `flash` 計畫：factory ← 救援映像、清 otadata）
- Create: `tools/ota_drill.py`（從一份好的建置做出壞映像：`corrupt`（中段翻位元、重算全檔 sha256）、`wrong-project`（改映像描述的專案名）、`truncated`（截掉尾巴、宣告的大小照實））
- Create: `docs/metalio-ota-drill.md`（四個情境的指令、預期 log、判定標準、結果表（主控者填））
- Modify: `DESIGN.md`（「未完成：Molt 救援演練」那句改成指向演練文件；結果由主控者上機後填）
- Test: `tests/test_ota_drill.py`（新）、`tests/test_firmware_layers.py`（新 hook 也是一對一）、`tests/test_device.py`

**Interfaces:**
- 救援映像＝同一份原始碼、`EW_RESCUE_IMAGE=y`：只有 Wi-Fi、node_core（宣告 `screen`、`fw`、`log`）、Molt 收 OTA；畫面是全螢幕「救援模式 RESCUE」（中文四個字用工具預先點陣化成一小段內嵌位元，不帶整份字型）＋版本、節點名稱、IP。同一個節點名稱與金鑰，Hub 認得它。
- 四個情境（寫進 `docs/metalio-ota-drill.md`）：
  1. 正常：`weave device ota publish --board metalio --version v0.2.N` → `weave device fw <節點>`：slot 換了、`pending=false`。
  2. 壞映像被拒：`tools/ota_drill.py corrupt|wrong-project|truncated <好映像> --out /var/tmp/…` → `weave device ota publish --board metalio --image … --version drill-bad-N --drill` → Molt 在第一塊（`ESP_ERR_INVALID_VERSION`）或 finish（驗證失敗）拒絕，slot 不變、節點照常。
  3. 開不起來自動退回：`bin/weave device build metalio --sdk-opt CONFIG_EW_DRILL_PANIC_AT_BOOT=y --fw-version drill-panic-1` → `--drill` 公告 → 裝置寫入、重開、開機就 panic → bootloader 退回舊槽；`weave device fw` 顯示 `rejected=true`，`weave device health` 記到 `panic`。
  4. 從 factory 救回：`weave device rescue <節點>` → 裝置回 factory，畫面「救援模式」、`weave device fw` 的 slot＝`factory` → 正常公告 → 回到 OTA 槽。
- `--drill` 規則：只有帶 `--drill` 才能公告帶 `sdk_opts` 的映像或 `tools/ota_drill.py` 做的映像；帶 `--drill` 時版號必須以 `drill-` 開頭；正式公告的規則不變。
- **主控者決定**：
  - 救援映像寫進 factory 的方式：主控者用 USB 燒一次（`weave device flash metalio --rescue --execute`），之後 factory 永不再寫；主映像一律走 OTA——一行理由：factory 本來就不能被 OTA 寫（Molt 規則），這是唯一一次不經 OTA 的寫入，而且不動 OTA 槽與 otadata 以外的東西。
  - 「開不起來」的演練用開機 panic；「開得起來但連不上 Hub」不在這一波加期限回滾——一行理由：卡死會被 task watchdog 重開而走回滾；加期限要改 Molt 的確認政策，屬於之後。

- [ ] **Step 1: Molt**：host 測試先寫（`judge_boot_factory`：沒有 factory→拒絕、已在 factory→不用動、其他→可以），實作 `boot_factory`（設 factory 為開機分區，不重開，呼叫者重開），`tests/host/run.sh` 與 `examples/component-smoke` 過，在 Molt repo commit；edgeweave 更新子模組指標。
- [ ] **Step 2: 寫失敗的測試** `tests/test_ota_drill.py`：`test_corrupt_image_differs_and_sha_matches_new_bytes`；`test_wrong_project_changes_only_the_descriptor`；`test_truncated_is_shorter`；`test_publish_refuses_drill_image_without_flag`；`test_drill_flag_requires_drill_version_prefix`；`test_rescue_build_is_lean`（救援建置的 sdkconfig 沒有 ew_runtime／ew_font／ew_system，大小上限 0x300000 有檢查）；`test_rescue_rpc_replies_before_reboot`（node-local-test 情境：回覆送出後才呼叫 `ota_boot_factory` 與 `restart`）；`tests/test_firmware_layers.py`：`ota_boot_factory` 在兼容層是一行對應、板子層不出現 `boot_factory`；`tests/test_device.py`：`test_metalio_flash_rescue_plan`（寫 factory 0x20000、清 otadata、最後一步 `watchdog_reset`）。
- [ ] **Step 3: 跑確認失敗**；**Step 4: 實作**；**Step 5: 跑確認通過**。
- [ ] **Step 6: 建置兩份**：`bin/weave device build metalio --test-values`、`bin/weave device build metalio --test-values --rescue`；回報兩份大小。
- [ ] **Step 7: 寫 `docs/metalio-ota-drill.md`**（結果表留空）。
- [ ] **Step 8: Commit** `molt 演練：boot_factory、sys.firmware.rescue、救援映像、演練映像工具與清單`

**主控者真機驗收**：OTA 到 v0.2.4；USB 燒救援映像進 factory（`--after watchdog_reset`，確認仍回到 OTA 槽的 v0.2.4）；照 `docs/metalio-ota-drill.md` 跑四個情境、填結果表、把 DESIGN.md 的狀態句改成「已在真機演練」。「上機要確認」13 在這一步做。
**owner 在裝置上看到**：平常沒變化；演練時會看到「救援模式」畫面，之後自己回到正常。

---

### Task 6: 穩定度監看（Hub／CLI，不出韌體）

**Files:**
- Create: `hub/nodehealth.py`（訂閱所有節點的 `node.sleep.woke`：記 `reset`、`boot`、韌體版本與 slot；`reset` 屬於異常（`panic`、`int_wdt`、`task_wdt`、`other_wdt`、`brownout`、`cpu_lockup`、`pwr_glitch`）時，同一個 (節點, boot) 只讀一次 `sys.log.tail`（上一次開機留在 RTC 記憶體的尾巴，40 行），寫進狀態目錄 `nodes/<名稱>/resets.jsonl`）
- Modify: `hub/hub.py`（啟動 nodehealth，一行）
- Create: `cli/health.py`；Modify `cli/device.py`（只加 `health` 的 parser 與轉呼叫）
- Test: `tests/test_node_health.py`（新）

**Interfaces:**
- `weave device health <節點> [--since 24h] [--json]`：印這段時間的開機次數（以 boot 序號算：連續兩次 woke 的 boot 差 > 1 的部分記成「沒看到的重開機」）、依原因分組的重開機數、最近一次異常（時間、原因、版本、log 尾巴 10 行）、目前已連續開機多久。trace 的讀取沿用 `cli/timeline.py` 的函式（import，不複製）。
- 不新增第二套 log 或事件：資料只來自既有的 `woke`（`reset`、`boot`）與 Molt 的遠端 log（`sys.log.tail`）。
- **主控者決定**：異常 log 只在 Hub 看到異常原因的那一次讀、存在狀態目錄、每個節點最多留 200 筆——一行理由：不需要 24 小時測試就能看出異常；上限避免檔案長大。

- [ ] **Step 1: 寫失敗的測試** `tests/test_node_health.py`（假 trace 檔＋假 Hub RPC）：`test_reconnect_with_same_boot_is_not_a_reboot`（light sleep 後重連）；`test_boot_gap_counts_missed_reboots`；`test_abnormal_reset_fetches_log_once_per_boot`；`test_normal_resets_do_not_fetch_logs`（`power_on`、`software`、`deep_sleep`）；`test_since_window_spans_rotated_trace_files`；`test_json_output_shape`；`test_resets_file_is_capped`。
- [ ] **Step 2: 跑確認失敗**；**Step 3: 實作**；**Step 4: 跑確認通過**；`make test`。
- [ ] **Step 5: Commit** `hub：節點穩定度監看（重開機次數、異常原因、異常前 log），weave device health`

**主控者驗收**：在正式場的 Hub 合併重啟後，`weave device health metalio-1 --since 2h` 有資料；之後每一版 OTA 後都跑一次，貼進驗收紀錄。
**owner 看到**：不用跑 24 小時測試，一個指令就知道這台最近重開過幾次、為什麼。

---

### Task 7: 系統層——裝置端 app host、前景 app、按鍵路由（v0.2.5）

**Files:**
- Create: `firmware/ew_system/`（可攜 C）：`ew_system.h`（對板子與 IDF 黏合的介面）、`apphost.c`（app 登錄、能力解析、handle 表、call／subscribe 路由、離線回覆）、`fgapp.c`（前景 app 生命週期）、`keyroute.c`（實體鍵→語意的對照表、長按、連續翻頁）、`prov_raster.c`（本機 `raster.text`，用 `ew_font`）、`prov_apps.c`（`sys.apps`）、`sysapps_table.c`（由產生器產生的內嵌表）
- Create: `firmware/idf/common/ew_system_idf/`（`ui` task、`net` task、NVS 小設定、`sys` 分區掛 FAT（wear levelling，路徑 `/sys`）、PSRAM 配置）
- Create: `runtime/embed_apps.py`（把 `firmware/sysapps/<id>/` 的 `app.toml` 與 `*.lua` 嵌成表）
- Create: `firmware/sysapps/home/`（這一版是簡單的 App 清單首頁，T8 換成小工具首頁）、`firmware/sysapps/about/`（本機：版本、slot、節點、Wi-Fi／Hub 連線、電量、開機次數；中文）
- Create: `tests/c/sys_host.c`→`build/fw/edgeweave-sys-host`（Linux 上的「裝置模擬」：node_core 的 host 平台＋ew_system＋rt_core＋ew_font，畫面輸出 PNG、輸入由 stdin 腳本注入）
- Modify: `firmware/idf/metalio/main/app_main.cpp`（改成：板子初始化 → `ew_system_start(&sysplat)`；測試圖改成 Kconfig 預設關）、`boards/metalio-e-ink4.toml`（拿掉 `home` 的 `input.button` 宣告：左鍵屬於系統）、`contract/capabilities.toml`（`sys.apps`）
- Test: `tests/test_ew_system.py`（新）、`tests/test_sysapps_host.py`（新）、`tests/test_firmware_layers.py`

**Interfaces:**
- 能力解析（`apphost.c`，SPEC §4.1-2 的本機那一半）：app 的每個 need 依序找 (1) 本機能力表＝node_core 宣告的能力（經 `node_local_call`）＋系統層的本機專用能力；(2) Hub 來源——**這一波是骨架**：介面 `ew_remote_source`（`bind`、`call`、`subscribe`）已定、實作一律回「沒有」；(3) 都沒有 → `optional` 的 need 是空、必要的 need 照 Hub 的規則讓 app 不啟動並在畫面上一行說明。綁到但之後斷線的能力，`call` 回 `{ok=false, error="offline: …"}`（和 `weave.lua` 現有的 `cap.online=false` 同一個形狀），不當機。之後 Hub 回來發 `found`。M3 接上 Hub 綁定時只換 (2) 的實作。
- `init` 訊息與 Hub 的 `hub/apphost.py` 同一個形狀（`needs`、`settings`、`store`、`app`、`metrics`），`weave.lua` 一行不改。
- 前景 app（`fgapp.c`）：同時只有一個 Lua state；開新 app 前 `rt_free` 舊的。錯誤或超限 → 關掉 app、回首頁、畫面最上面一行「『某 App』停下來了：原因」、寫遠端 log；系統不重開機。
- 按鍵路由（`keyroute.c`，SPEC §11-4、設計稿 SetKeys）：
  - 左（蓋板 x=80）：點＝回首頁（系統攔截，正在跑的那一輪先 `rt_request_abort`）；長按＝通知中心（T8 之前是空頁）。
  - 中（x=240）：`prev`；長按＝`prev` 的 `long`（app 的翻頁慣例：跳第一頁，`layout` 函式庫提供）。
  - 右（x=400）：`next`；長按＝`next` 的 `long` 後每 1 秒自動送一次 `click` 直到放開（連續翻頁）。
  - 音量＋／−：預設當 `next`／`prev`；設定（T9）可改成自己的 `vol_up`／`vol_down`。
  - 側上（GPIO0）：系統先整頁刷新一次（清殘影），再把 `click` 送給前景 app 的 `side`（app 自己同步）。
  - 電源鍵：只給電源政策（T4）。
  - 對照表是資料（`ew_keymap`），T9 的設定與 T10 的關機畫面都讀同一份。
- 觸控：前景 app 的 `input.touch`；light sleep 叫醒的那一下吃掉。
- 遠端 app（Hub 上的 app 綁了這台的 `display.scene`）：`scene_gate` 在前景不是它時回 STASH、存最後一張；`sys.apps.list` 把它列成「遠端」項目，打開時把存的那張送給 node_core 畫、輸入照舊經 node_core 發給 Hub。
- 本機專用能力（不放進給 Hub 的宣告）：`raster.text`（本機）、`sys.apps`（`list`、`launch`、`stop`；權限 control，系統 app 自動有）。
- 開機救援組合鍵：開機後 5 秒內按住音量−連續 5 秒 → 畫面「進入救援模式…」→ node_core `node_request_rescue()`（T5 的 `ota_boot_factory`）。
- 系統 app 的來源介面 `ew_app_source`：這一波只有「內嵌」；SD 卡 `SD:/apps/<id>/`（同名優先）留介面給 M3。
- **主控者決定**：
  - 系統 app 放 `firmware/sysapps/`（2026-11-24 開源重整：不放 examples/、不放根目錄），和 Hub 部署的 app 分開——一行理由：系統 app 不該被 Hub 部署到別的節點，但寫法、測試工具和一般 app 完全一樣。
  - `raster.text`（本機）這一波不宣告給 Hub——一行理由：Hub 的綁定還沒有「本機優先」規則，宣告出去 Hub 上的 app 可能綁到裝置這個回覆只有 4 KB 的提供者而變慢；M3 加規則時再宣告。
  - `ui` task 堆疊 24 KB 放內部 RAM、Lua heap 放 PSRAM——一行理由：Lua 的 C 堆疊深度不能放 PSRAM（flash 操作時會出事）；內部 RAM 目前剩 241 KB。
  - 拿掉 `home` 的 `input.button` 宣告（契約不變，只是這塊板子少宣告一顆）——一行理由：SPEC §11-4「左鍵永遠屬於系統，app 拿不到」，Hub 上的 app 也一樣拿不到。

- [ ] **Step 1: 寫失敗的測試**：
  - `tests/test_ew_system.py`（`edgeweave-sys-host` 腳本情境）：`test_local_first_then_offline`（本機有的能力綁本機、本機沒有的必要能力→app 不啟動並顯示一行、選用的→空）；`test_call_after_hub_lost_returns_offline_shape`；`test_unknown_method_returns_not_supported`；`test_home_key_aborts_busy_app_within_one_turn`（app 跑 `while true do end`，送左鍵 → 回首頁的時間 ≤ 一輪指令上限）；`test_app_memory_bomb_returns_home_with_error_line`；`test_app_cannot_bind_home_or_power`；`test_volume_keys_page_by_default`；`test_right_long_auto_repeats_every_second_until_release`；`test_side_key_full_refresh_then_forwarded`；`test_remote_scene_stashed_until_opened`；`test_wake_touch_is_swallowed`；`test_rescue_combo_calls_boot_factory_once`。
  - `tests/test_sysapps_host.py`：`about` 與 `home` 在 `edgeweave-sys-host` 上跑，輸出 PNG 與存檔的參考圖逐像素相同（參考圖由同一工具產生後人工檢視一次再存，之後當回歸）；同一份 `firmware/sysapps/about` 也在 Linux 的 `weave-rt`＋Hub 的 `AppHost`（假能力）上跑得起來（證明沒有裝置專用 API）。
  - `tests/test_firmware_layers.py`：`test_system_layer_is_portable`（`firmware/ew_system` 不出現 `esp_`、`freertos`、`molt`、`ota::`）；`test_board_layer_does_not_reach_into_the_system_layer`（板子層只 include `ew_system.h`）；`test_weave_lua_embedded_by_path_only`。
- [ ] **Step 2: 跑確認失敗**；**Step 3: 實作 ew_system 與 host 模擬**；**Step 4: 系統 app**；**Step 5: IDF 黏合與 Metalio 接線**；**Step 6: 跑確認通過**。
- [ ] **Step 7: `weave mock` 出圖**：`home`、`about` 兩頁的 PNG 放 `docs/design/metalio-ui/v0.2.5/`，回報時附上，主控者先給 owner 看。
- [ ] **Step 8: 全套與建置**；回報映像大小、開機後內部 RAM、從開機到首頁可操作的時間（log 的時間戳）。
- [ ] **Step 9: Commit** `系統層：裝置端 app host（本機優先、離線不當機）、前景 app、按鍵路由、關於本機`

**主控者真機驗收**：OTA 到 v0.2.5；開機直接進首頁（App 清單）、點「關於本機」看中文資料；左鍵回首頁；關掉 Wi-Fi：首頁與關於本機照常，連線那一欄顯示離線；裝一個故意無窮迴圈的測試 app（Kconfig 開關 `EW_SYS_TESTAPPS`，不進正式版）→ 被停掉、回首頁、一行錯誤、`weave device health` 的 boot 不變；開機按住音量−進救援模式一次（再由 Hub 推回）。
**owner 在裝置上看到**：開機不再是測試圖，而是自己的首頁與「關於本機」；左鍵永遠回首頁。

---

### Task 8: 系統 app——小工具首頁、全部 App、待機頁（v0.2.6）

**Files:**
- Create: `firmware/ew_system/prov_widget.c`（`ui.widget`：快照存 PSRAM＋`/sys/widgets/<app>.cbor`）、`prov_notify.c`（`sys.notify` 骨架）
- Rewrite: `firmware/sysapps/home/`（小工具首頁，設計稿 Main）；Create `firmware/sysapps/applist/`（AppList）、`firmware/sysapps/standby/`（Standby）、`firmware/sysapps/notify/`（Notify 的骨架）、`firmware/sysapps/homeedit/`（HomeEdit 的骨架）
- Modify: `firmware/sysapps/about/`（發布一張「本機」小格小工具）
- Modify: `runtime/lua/layout.lua`（加 `weave.layout.hit(regions, x, y)` 點選判定與 `pager` 翻頁小工具：`prev` 長按跳第一頁；Hub 與裝置共用）
- Modify: `contract/capabilities.toml`（`ui.widget`、`sys.notify`）、`boards/metalio-e-ink4.toml`（宣告 `ui.widget`，讓 Hub 上的 app 之後也能發小工具）、`hub/apphost.py`（`app.toml` 的 `[widget] sizes` 照讀、不影響既有 app）
- Modify: `firmware/ew_system/` 電源接線：`ENTER_STANDBY` 時啟動 `standby` app，計時器醒來時讓它重畫時鐘
- Test: `tests/test_sysapps_host.py`（加）、`tests/test_layout_hit.py`（新）、`tests/test_contract.py`

**Interfaces:**
- `ui.widget`（契約新種類）：方法 `publish(size, scene)`（size：`small`＝半寬、`wide`＝整排；scene 是以小工具左上角為原點的場景片段，系統驗證並限制在格子裡）、`clear()`、`list()`（回 `[{app, size, at, scene}]`，首頁用）。App 在 `app.toml` 宣告 `[widget] sizes = ["small"]`，`needs` 裡照常宣告 `kind = "ui.widget"`；沒有新的 weave API。App 沒在跑時首頁照樣畫最後一張並標時間（SPEC §11-10）；遠端 app 的快照在 Hub 斷線時標灰。
- 首頁（Main）：狀態列（時間、鈴鐺數、電量）、日期、小工具兩欄（小格兩欄、整排一欄）、最下面「全部 App ›」；右鍵（或音量＋）到「全部 App」；長按空白處進編輯首頁。只重刷有變的格子（node_core 的局部刷新決策本來就只刷改變的外框）。
- 全部 App（AppList）：內建、SD（M3 之前沒有）、遠端三種標記；點開＝`sys.apps.launch`；長按一個 App → 它的設定頁（T9 之前顯示「還沒有設定」）。
- 待機頁（Standby）：大數字時鐘（96 px）、日期、下一個行程與待辦（**骨架**：沒有 PIM 提供者時那兩格不出現）、主機狀態（沒有提供者時不出現）、電量、「點一下畫面回到使用狀態」；不另做版面，沿用首頁小工具的快照（字放大）。
- **骨架**（介面完整、內容最少）：
  - 通知中心（`sys.notify` 的 `list`、`count`；`post` 只給系統用，這一波只有系統自己發「有新版」一種；
  - 編輯首頁（只做上移、下移、拿掉、恢復預設；「還可以加的」清單列出宣告了 `[widget]` 但沒放上首頁的 app）。
  - 裝置 app（Devices）這一波**不做**，App 清單不列。
- **主控者決定**：
  - `ui.widget` 做成能力（不是 weave API）、由裝置的系統層提供——一行理由：DESIGN 4.6 的判斷規則：這是「這台機器的首頁」的語意，做成能力後本機 app 與 Hub 上的 app 用同一條路發小工具，不用新增 API。
  - 快照存 `sys` 分區 FAT（重開機後首頁照樣有內容），每個 app 一份、上限 16 KB——一行理由：NVS 只有 24 KB 放不下；上限防止一個 app 吃光分區。
  - 沒有 PIM 之前首頁的小工具只有「本機」與（Hub 上的 app 發來的）遠端快照，加一張「還沒有小工具」的說明格——一行理由：不能為了好看先寫死假資料。

- [ ] **Step 1: 寫失敗的測試**：`test_home_shows_latest_snapshot_per_app`；`test_snapshot_survives_reboot`（sys-host 模擬重開）；`test_widget_scene_clipped_to_cell`；`test_oversized_snapshot_rejected`；`test_remote_snapshot_greyed_when_offline`；`test_next_goes_to_applist_and_left_returns_home`；`test_long_press_blank_opens_homeedit`；`test_homeedit_reorder_persists`；`test_standby_redraws_clock_on_timer_only_partially`（第二次只刷時鐘那一塊）；`test_notify_badge_count`；`tests/test_layout_hit.py`：`hit` 的邊界（含右下角、重疊時取最上層）、`pager` 的 `prev` 長按跳第一頁；每頁的 PNG 回歸（參考圖同 T7 的做法）。
- [ ] **Step 2–6**：確認失敗 → 實作 → 確認通過 → `weave mock` 出 Main、AppList、Standby、Notify、HomeEdit 的 PNG 到 `docs/design/metalio-ui/v0.2.6/` → `make test`、建置。
- [ ] **Step 7: Commit** `系統 app：小工具首頁（快照）、全部 App、待機頁、ui.widget；通知中心與編輯首頁骨架`

**主控者真機驗收**：OTA 到 v0.2.6；首頁↔全部 App 用右鍵、音量鍵、左鍵來回；「本機」小工具在電量變化後更新；重開機首頁仍有快照；閒置 3 分鐘進待機頁、10 分鐘後時鐘局部更新、觸控回到原來那一頁；讀回 framebuffer 與 mock PNG 比對。
**owner 在裝置上看到**：設計稿的首頁版面、全部 App、待機畫面；鈴鐺與通知頁存在但通常是空的。

---

### Task 9: 設定——系統設定與宣告式 App 設定（v0.2.7）

**Files:**
- Create: `firmware/ew_system/prov_settings.c`（`sys.settings`：系統設定的讀寫（NVS）、App 設定的宣告與值（NVS `appset/<app>`）、改值時發事件給前景 app）
- Create: `firmware/sysapps/settings/`（Settings 一層選單＋子頁：網路、按鍵、顯示、省電、通知、App、系統與更新；AppSettings 由系統依宣告畫）
- Modify: `hub/apphost.py`（`load_app` 讀宣告式 `[settings.<key>]`：`kind` = `choice`／`toggle`／`number`／`text`、`options`、`default`、`min`／`max`；舊的 `key = value` 寫法照舊有效＝不出現在設定頁的值）、`cli/`（`weave set` 依同一份宣告驗證）
- Modify: `.agents/skills/weave-app/`（宣告格式說明）、`contract/capabilities.toml`（`sys.settings`；app.toml 設定宣告格式寫在契約說明）
- Modify: `firmware/ew_system/keyroute.c`、`power_policy.c` 的呼叫端（讀設定）
- Test: `tests/test_settings_decl.py`（新）、`tests/test_sysapps_host.py`（加）

**Interfaces:**
- 系統設定（每項只有幾個大選項，SPEC §11-5、設計稿 Settings）：
  - 網路：顯示 Wi-Fi／4G／借網路狀態（**唯讀骨架**；新網路密碼由主機或手機傳過來那條路屬於之後）。
  - 按鍵：音量鍵＝翻頁／調音量；側上鍵＝重新整理／打開通知（「按住說話」不列，麥克風還沒做）。
  - 顯示：殘影清除 少／平衡／多（對應 `partial_max` 8／4／2）。
  - 省電：待機時間 1／3／10 分鐘（「自動」那一檔是功耗自動優化那一波）。
  - 通知：「要我決定的」震動／不震（**骨架**：存值，來源之後接）。
  - App：列出 App（內建／遠端）、點進去＝App 設定頁；「換回上一版」「移除」是 M3 的事，這一波不出現。
  - 系統與更新：版本、slot、是否待確認、Hub 連線、最近 24 小時重開機次數（節點自己的 boot 計數）；「更新由 Hub 推送」說明文字。
- App 設定頁（AppSettings）：系統依 `app.toml` 的宣告畫，值經 `weave.settings` 讀（`init` 帶入），改了發 `settings` 事件；最下面列出權限（連網路、發通知、控制其他裝置，**唯讀**，四類「自動／先問我」由 Hub 管）。兩個入口（App 標題列齒輪、設定 › App）到同一頁。「放在首頁：不放／小格／整排」也在這頁（寫進 T8 的首頁排列）。
- **主控者決定**：
  - 系統設定與 App 設定的值都存 NVS（M3 之後 App 設定跟著 App 存 SD／sys）——一行理由：值很小；NVS 有斷電保護。
  - 舊的 `key = value` 設定保留原意、不顯示在設定頁——一行理由：現有 app（既有的狀態看板 app 等）一行不改照跑。

- [ ] **Step 1: 寫失敗的測試**：`test_decl_parse_kinds_and_defaults`；`test_plain_settings_still_load`（現有 `apps/*/app.toml` 全部照舊載入、值不變）；`test_weave_set_validates_choice_and_range`；`test_settings_page_drawn_from_declaration`（PNG 回歸）；`test_changing_setting_sends_event_to_running_app`；`test_volume_key_setting_changes_routing`；`test_standby_minutes_setting_reaches_power_policy`；`test_afterimage_setting_maps_to_partial_max`；`test_permissions_are_read_only`。
- [ ] **Step 2–6**：確認失敗 → 實作 → 確認通過 → mock PNG（Settings、SetKeys、SetNetwork、SetApps、AppSettings）→ `make test`、建置。
- [ ] **Step 7: Commit** `設定：系統設定與 app.toml 宣告式 App 設定（系統代畫、weave set 同一份驗證）`

**主控者真機驗收**：OTA 到 v0.2.7；改音量鍵用途後翻頁行為跟著變；改待機時間後真的照新時間睡；改殘影清除後 log 的 `partial_max` 變；從 App 標題齒輪與設定 › App 進到同一頁。
**owner 在裝置上看到**：設定頁與各子頁，每項只有幾個大選項。

---

### Task 10: 基本電源（二）——動態關機畫面、深睡、低電量關機（v0.2.8）

**Files:**
- Create: `firmware/ew_system/shutdown_screen.c`（用場景渲染器＋`ew_font` 在 C 裡現畫；不經 Lua）
- Modify: `firmware/ew_system/power_policy.c`（深睡階段、低電量規則）、`firmware/idf/metalio/main/power_main.c`、`components/metalio_board/board_power.cpp`（深睡喚醒來源）、`SOURCE.md`
- Test: `tests/test_shutdown_screen.py`（新）、`tests/test_metalio_power.py`（加）

**Interfaces:**
- 關機畫面（SPEC §11-8、設計稿 Shutdown；版面參考原廠 `tools/a2i1/bg_shutdown.png`）：拿掉 QR code 與品牌字樣；右側四個標籤對準實體鍵（由上而下：側上、音量＋、音量−、電源；參考座標：標籤區 x≈384–480，y≈146–216、296–372、418–494、560–640），底部三個（x≈0–84、200–320、358–480，y≈730–800），每個標籤印**目前**對照表（`ew_keymap`）的用途；中間放「已關機」、關機時間（`sys.clock`；沒有對時就不印）、關機時電量、關機前未完成的待辦（**骨架**：沒有待辦提供者就不印這一區）、「按住電源鍵開機」。整頁刷新後才呼叫 `board::power_off_now()`。
- 深睡（SPEC §4.2）：電池、待機頁之後再閒置 30 分鐘 → 深睡；喚醒來源 GPIO3（電源鍵）＋GPIO1（觸控），用 ext1 任一為低；醒來＝重開機回首頁（app 自己用 `weave.store` 存狀態）。**插 USB 時不深睡**（`board::usb_present()`）。
- 低電量關機（照 [CZ] `battery_uv_shutdown.cc:21,86-104`）：VBAT < 3200 mV 且沒有在充電（BQ27220 電流 ≤ 5 mA）→ 低電量關機畫面、等 2000 ms、關機；CX25601N 的欠壓 BATFET（≤ 3100 mV、無輸入）照第一波原樣保留。
- **主控者決定**：
  - 關機畫面用 C 畫、不用 Lua app——一行理由：關機一定要成功，不能依賴可能正壞掉或記憶體用光的 Lua 執行環境。
  - 深睡用 ext1（GPIO3、GPIO1 任一為低）——一行理由：S3 的這兩腳都是 RTC GPIO；照 SPEC 讓觸控也能叫醒。原廠沒有深睡（它在待機 30 分鐘後直接關機，[CZ] `power_policy_priv.h:28-33`），這是記進 SOURCE.md 的偏差。

- [ ] **Step 1: 寫失敗的測試**：`test_shutdown_png_matches_reference`（sys-host 出圖，參考圖由主控者對照設計稿與原廠圖檢視後存）；`test_labels_follow_current_keymap`（改音量鍵用途 → 標籤跟著變）；`test_no_qr_or_brand_text`（場景裡沒有原廠字樣、沒有大於 100×100 的 image 元素）；`test_shutdown_draws_before_power_off`（呼叫順序）；`test_deep_sleep_after_30_min_on_battery_only`；`test_usb_never_deep_sleeps`；`test_low_battery_rule_matches_factory_thresholds`；`test_deep_sleep_wake_sources_ext1_gpio3_gpio1`。
- [ ] **Step 2–5**：確認失敗 → 實作 → 確認通過 → `make test`、建置。
- [ ] **Step 6: Commit** `電源：動態關機畫面（按鍵用途、時間、電量，無 QR）、深睡、低電量關機`

**主控者真機驗收**：OTA 到 v0.2.8；長按電源鍵 → 關機畫面的標籤對準實體鍵（拍照給 owner）、斷電後畫面留著；改音量鍵用途再關機，標籤跟著變；電池閒置 33 分鐘以上 → 深睡，電源鍵與觸控叫醒回首頁；插 USB 不深睡；量一小時待機耗電（電量計讀數）寫進回報。「上機要確認」7、8、11、12 在這一步做。
**owner 在裝置上看到**：原廠那種按鍵說明的關機畫面（我們的用途、沒有 QR code），長時間不用會深睡。

---

## 上機要確認（原廠原始碼查不到、或原始碼與說明不一致）

1. **開機要按電源鍵多久**：原廠韌體沒有開機鎖電的程式，開機由電源晶片處理（[CZ] `config.h:23` 只寫「电源键（开关机芯片）」）；設計稿寫「按住電源鍵 2 秒開機」。真機量最短按壓時間。（T4）
2. **硬體會不會自己長按斷電**：SPEC §2 說「長按 3 秒硬關機由電源 IC 處理」，但原廠韌體自己偵測 3 秒長按、畫完關機圖才送脈衝（[CZ] `power_hw.cc:361-384`）。若硬體真的 3 秒就斷電，關機圖不可能畫完。真機：讓韌體不理電源鍵，按住 15 秒看會不會斷電、幾秒斷。（T4）
3. **PWR_KEY_PULSE 方波多久斷電、USB 接著時會不會斷**：原廠是 100／100 ms 無限迴圈直到斷電。（T4、T10）
4. **MAIN_PWR（P0.6）供電給誰**：原廠待機會關它；我們為了觸控叫醒不關。確認觸控、面板、TCA9555 不在這條電上，以及不關它的待機電流。（T4）
5. **CST816S INT 的行為**：自動睡眠時觸碰會不會拉 INT、手指按住時 INT 是脈衝一次還是持續；原廠沒有任何 INT 相關暫存器寫入（`0xFA`／`0xEC`／`0xFE`）。（T4）
6. **TCA9555 INT（GPIO2）**：音量鍵變化是否可靠拉低並在讀輸入後放開；P1.4 ACCEL_INT（加速度計沒初始化）會不會一直把 INT 拉住。（T4）
7. **蓋板中鍵、右鍵**：原廠 `config.h` 註解是 NEXT＝x 240、PREV＝x 400，但原廠關機圖（`tools/a2i1/bg_shutdown.png`）印的是中＝「返回/上一页」、右＝「前进/下一页」，和 SPEC §11-4 一致。本計畫照 SPEC 與關機圖（中＝上一頁、右＝下一頁）；真機點一次確認蓋板圖示。（T7）
8. **關機畫面標籤是否對準實體鍵**：座標取自原廠關機圖與設計稿。（T10）
9. **SNTP 在家裡網路是否通、PCF8563 斷電後時間是否還在**（有沒有備援電源）。（T4）
10. **light sleep 的實際電流、喚醒延遲**，以及 GPIO0（側上鍵，strapping 腳）當喚醒來源是否穩定。（T4）
11. **深睡電流與 ext1 喚醒**；深睡期間 TCA9555 的輸出（USB_MUX_SEL）是否保持高。（T10）
12. **VBUS_STAT 讀值**：接 USB 電腦、接充電器、沒接三種情況的 REG 0x1E bits[2:0]。（T4、T10）
13. **從 factory 救援**：`esp_ota_set_boot_partition(factory)` 在開了回滾的設定下能不能正常切換，救援映像在 factory 開機後 Hub 認得它、推得進 OTA 槽。（T5）
14. **Lua 指令數與時間的換算**：自我測試的 `instr_per_s`，用來校正 2,000 萬條／輪。（T1）
15. **映像大小**：加上字型與系統層後主映像是否還在 3.25 MB 以內。（T3、T7）

## 與 spec 不一致的地方（主控者的處理）

1. **備用字型放哪裡**：SPEC §4.1-6 寫 flash 的 `sys` 分區；但 owner 的規矩是「每一版都要能以韌體 OTA 交付」，而韌體 OTA（Molt）只寫 app 槽，`sys` 分區的內容沒辦法經 OTA 送達，只能 USB 燒。**處理**：字型與系統 app 都編進韌體映像（跟著 OTA 更新、跟著回滾）；`sys` 分區改放執行期資料（小工具快照，之後 M3 的 `weave.store`）。T3 同步改 SPEC §4.1-6 的那一句。若 owner 堅持放 `sys` 分區，需要 Molt 多一個「資料分區推送」功能，另開任務。
2. **電源鍵長按**：SPEC §2 說由電源 IC 處理 3 秒硬關機；原廠韌體是自己偵測 3 秒、畫關機圖、再用 PWR_KEY_PULSE 關（證據見上機要確認 2）。本計畫照原廠韌體的做法，硬體行為上機確認後改寫 SPEC §2。
3. **觸控中斷**：任務要求「照原廠的做法改成中斷」，但原廠其實是每 10 ms 輪詢（[CZ] `lv_adapter_display.cc:194,458-468`），沒有註冊 INT 回呼，light sleep 也不靠觸控叫醒（[CZ] `power_hw.cc:405-424` 只開 GPIO3＋計時器）。本計畫改成中斷並讓觸控叫醒，列為 SOURCE.md 的偏差（理由：省電、owner 要觸控叫醒）。
4. **中鍵／右鍵**：見上機要確認 7；原廠程式碼和原廠自己的關機圖相反，本計畫跟 SPEC §11-4。

## 主控者決定（彙整；各任務內有一行理由）

T1：Lua 64 位元整數＋double；heap 2 MB／上限 4 MB、2,000 萬條指令／輪；Linux 用時間上限、裝置用指令上限。T2：本機 show 當場上屏。T3：Big5 常用字＋系統用字；16／28 px＋96 px 數字；Bold；字型編進映像；先不加避頭點。T4：USB 接著不 light sleep；睡前停 Wi-Fi；UTC+8、SNTP 兩個公開伺服器；簡易關機畫面過渡。T5：救援映像 USB 燒一次；不做期限回滾。T6：異常才讀 log、每節點 200 筆。T7：`firmware/sysapps/` 獨立目錄；本機 `raster.text` 不宣告給 Hub；ui task 堆疊放內部 RAM；拿掉 `home` 鍵宣告。T8：`ui.widget` 是能力；快照存 `sys` FAT、每個 16 KB；沒有假資料。T9：設定值存 NVS；舊寫法保留。T10：關機畫面用 C 畫；深睡 ext1。

## 不在這一波（介面已留）

- M3：SD 卡 app 載入與 Hub 推送安裝（`ew_app_source` 的 SD 來源）、裝置 app 向 Hub 借能力（`ew_remote_source` 的實作、Hub 綁定加「本機優先」規則）、`weave.store` 存 SD／sys、App 的換回上一版與移除、SD 字型（`ew_font_source` 的 SD 來源）。
- M5 4G（設定頁網路只顯示）、M6 借網路、SPEC-PIM（行事曆／待辦／記事；首頁、待機、關機畫面的那幾格是骨架）。
- 通知來源能力與「需要決定」直接選、裝置 app（Devices）、編輯首頁的完整版、功耗自動優化（SPEC §11-11）、背景 app、閱讀。
