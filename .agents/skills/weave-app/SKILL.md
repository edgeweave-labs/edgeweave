---
name: weave-app
description: 寫、改、驗證 EdgeWeave app（apps/<name>/ 的 app.toml＋main.lua）時使用。照「設計確認 → 模擬驗證 →（真機，P3 才有）」三步做；所有操作只經過 bin/weave。
---

# 寫 EdgeWeave app

app 只對**能力**寫，不對某一塊板子寫。同一份 app 要能在電子紙、C6 彩色螢幕、以後任何板子和模擬器上不改一行就跑。
所有操作只經過 `bin/weave`（唯一入口）；輸出預設只有幾行摘要，完整內容在 `out/logs/`，要機器可讀就加 `--json`。
指令輸出的長 log 不要整份讀，用 `grep` 依關鍵字找（例如 `grep app_error out/trace.jsonl`）。

## 0. 開工前

```
bin/weave doctor             # 逐項檢查環境；有 [缺] 先處理（建置產物缺的話跑 make）
```

寫 app 的 API 說明由契約產生，看這份、不要憑記憶：`build/gen/api.md`（`make gen` 產生；`bin/weave demo`、`make test` 也會產生）。
範例：`apps/comfort/`（`app.toml` 宣告需要的能力，`main.lua` 是 app）。

## 1. 設計確認（畫面長什麼樣還沒定時，先做這步）

沒有人確認過畫面長相之前**不要寫 app**。（只是改顏色、間距這種明確要求可以直接做。）

1. 對每一種要支援的螢幕，手寫一份場景 JSON（格式見 `build/gen/api.md` 的「場景」；mask 的 bits 用 `bits_hex` 或 `bits_b64`）。
2. 用板子的真規格驗證並出圖：

```
bin/weave mock waveshare-esp32-s3-epaper-1.54g scene.json -o out/design-epaper.png
bin/weave mock waveshare-esp32-c6-touch-lcd-1.83 scene.json -o out/design-c6.png
```

- 中文（或任何 ASCII 以外的字）用 `raster_text` 捷徑，不用自己算遮罩：`{"kind":"mask","raster_text":"AI 用量","px":16,"x":4,"y":4,"color":"black"}`（`px` 是字高；靠右對齊用 `"right": 右緣 x` 代替 `x`）。
- 場景不合規格會被整份拒絕，並印出**第幾個元素、違反哪一條**（例如 `元素 #1：glyph_missing`），exit code 1，不會出圖。
- 這是設計預覽：沒有經過 Hub、不是節點讀回來的，**不能當驗收證據**。
- 把兩張圖給人看，確認後才進下一步。板子 id 看 `boards/*.toml`。

## 2. 寫 app 並在模擬節點上驗證

```
bin/weave app new <name>             # 從範本產生 apps/<name>/（已存在會拒絕覆蓋；--dry-run 只列出會建立的檔案）
```

寫法規則（細節在 `build/gen/api.md`）：

- 會睡覺／電子紙這類省電螢幕：內容沒變就不要 `show`（每次刷新都耗電）；每個週期仍用 `node.sleep` 的 `hint(秒)` 或 `show(scene, 秒)` 的第二個參數告訴節點「下次什麼時候再來」。
- app 自己的設定放 `app.toml` 的 `[settings]`（頂層可有 `interval_minutes`），main.lua 用 `weave.settings` 讀；`weave.now()` 是單調時鐘，日期時間要向提供者要。
- 「一列一個項目」的畫面用 `weave.layout.bar_list`／`notice`，不要自己算座標；它會依螢幕選字級、挑顏色、列數太多時自動縮。

- 不要在 `main.lua` 出現板子 id、寬高數字；尺寸、調色盤、字級都從 `.spec` 讀，排版用 `weave.layout`。
- 每個需要的能力寫進 `app.toml` 的 `[needs.<名字>]`：`kind`、`count`（`one`／`all`）、`optional`、`where`。
  選用而沒有時 `weave.need()` 回 `nil`，要判斷。
- 呼叫方法一定檢查 `res.ok`；被拒絕（場景不合規格、離線、權限不足）時 `res.error` 是原因，寫進 `weave.log`。
- 沙箱只有 `weave`、`string`、`table`、`math`、`coroutine`；沒有 io／os。`print` 等於 `weave.log`。

一個指令跑完整驗證（示範 app comfort；要驗你的 app 就先看下面的手動流程）：

```
bin/weave demo                       # 結束碼 0；產生 out/epaper.png、out/c6.png、out/trace.jsonl
bin/weave demo --board <板子 id 或 .toml> # 多加一塊假板子，驗證 app 不改就能顯示或被明確拒絕
bin/weave demo --no-host             # 不啟動 host 服務節點（沒有 raster.text），看 app 的退路
```

驗自己的 app（三個終端機，或後台執行）：

```
bin/weave app run apps/<name>                          # 前景：啟動 Hub 並載入 app，Ctrl-C 結束
bin/weave sim waveshare-esp32-s3-epaper-1.54g --name epaper   # 另一個：電子紙假節點
bin/weave sim waveshare-esp32-c6-touch-lcd-1.83 --name c6     # 另一個：C6 假節點
bin/weave pool                       # 看能力池：哪些節點、哪些能力、規格
bin/weave set epaper temp 24.5       # 注入感測值（也能對觸控注入 JSON 事件）
bin/weave press c6 boot              # 模擬按下按鈕（down、up、click）
bin/weave shot c6 -o out/c6.png      # 從節點讀回畫面存成 PNG（會附身分證據）
```

app 要等它**必要**的能力都出現在能力池後才啟動（再等 0.6 秒讓同時上線的節點到齊）；
啟動時綁定就固定了，所以選用的能力（例如 raster.text）要先於 app 上線。

### 驗證時間相關的邏輯（定時輪詢、退避、強制重畫）：用虛擬時鐘，不要真的等

`weave app run` 是真實時間，只適合看「這一次」的畫面。要驗 15 分鐘輪詢、30 分鐘退避、2 小時強制重畫，用測試環境：
`AppHost(hub, 目錄, virtual_clock=True)` 啟動 `weave-rt --virtual-clock`，之後 `host.advance(秒)` 才會往前，
app 的 `weave.sleep`／`weave.every`／`weave.now` 都跟著走，途中到期的睡眠依序各在它到期的那一刻醒來。
資料來源、`node.sleep` 的計時要用同一個假時鐘（`SimNode(..., clock=)`、`UsageSource(..., clock=)`）。
完整範例：`tests/support_aiq.py`（`AiqEnv.tick(秒)`）與 `tests/test_ai_quota.py`。app 沒有 `require` 其他檔案的能力，
所以時間規則直接寫在 `main.lua`，靠這種端到端測試驗，不靠單元測試個別函式。

### 資料來源（能力提供者）與假資料

app 不自己跑指令或連網；要新的資料就做成能力（例子：`usage.ai`，核心在 `sim/usage.py`，契約在 `contract/capabilities.toml`）。
- 測試用 `apps/<name>/fixtures/` 的假資料，不要在單元測試裡叫真的外部程式（例：`sim.usage.FixtureRunner`）。
- 手動看：`bin/weave sim host services --name host --usage-fixture apps/ai-quota/fixtures/one-95.json`（假的 usage tool）；
  不加 `--usage-fixture` 就是真的 usage tool，設定檔看 `config/usage-ai.example.toml`（`EDGEWEAVE_USAGE_CONFIG` 指到你的檔案，要設在 `sim` 那個行程的環境裡）。
- 真資料可能含帳號資訊：真的輸出只放 `/var/tmp`，不要 commit；圖和 log 出現 `@` 就是漏了。
- 驗收圖：`make shots-ai-quota` 重新產生 `apps/ai-quota/shots/sim-*.png`（節點讀回的畫面）；`sim-live.png` 要真的 usage tool，手動用 `weave shot` 產生。

### 驗收要看什麼

- **看圖**：每種尺寸都不切字、不重疊、顏色在該螢幕的 palette 內（電子紙只該有白黑紅黃）。
- **看 trace**（`out/trace.jsonl`，一行一個 JSON）：`bind` 看綁到了誰、`rpc_reply` 的 `result` 看螢幕有沒有接受場景、
  `app_error`／`app_log` 看 app 自己回報的事。`grep '"app_error"' out/trace.jsonl` 應該沒有輸出。
- **證據**：`bin/weave shot <node> --json` 會回 `node_id`、`boot_id`、像素 `sha256`；
  `boot_id` 每次啟動都不同，要和 `bin/weave pool` 裡的開機編號一致，才算「這一次開機的即時結果」。
  快取的狀態、「送出成功」、「重連成功」都不算驗收。

## 3. 真機驗證（P3 才有，現在沒有）

真機韌體、真機的 `shot`、claim、Molt 更新都還不存在。**模擬的結果不得當成真機結果**；
交付時要寫明「只在模擬節點上驗證過，真機沒驗到：真的輸入、顯示效果（電子紙殘影、刷新時間）、耗電、連線」。

## 出問題時

| 現象 | 先看 |
| --- | --- |
| `app 啟動失敗`／`bind_failed` | `bin/weave pool`：需要的能力有沒有在池子裡；`app.toml` 的 `kind`／`where` 有沒有寫對 |
| 畫面沒更新 | trace 裡該螢幕的 `rpc_reply` 的 `result.error`（場景被拒絕時有第幾個元素、哪一條規則） |
| 中文標題變英文 | 池子裡沒有 `raster.text`（host 服務節點沒起來，或這台沒有 Noto Sans CJK TC：`bin/weave doctor`） |
| `weave-rt` 沒有 | `make`（或 `make build/weave-rt`） |
| 要看完整輸出 | 指令最後一行 `完整輸出：out/logs/…` |

改測試或核心程式前先讀 `AGENTS.md`；新增能力、改契約、改場景規則不屬於寫 app，不要在 app 裡繞過。
