# SPEC-HOST-ACTIONS：主機動作目錄（host.actions）

日期：2026-11-19　狀態：實作於分支 `feat/host-actions`，模擬驗證完成；真機與正式場未驗。

## 1. 要解決什麼

touch-bar app 的鍵原本是 `app.toml [settings]` 裡的靜態清單（`Q7`、`35%` 都是假的），點了只反白。

依 AGENTS.md 的規則，這是一個新的**能力**（種類、方法、型別只在 `contract/capabilities.toml` 定義），提供者放在 host 服務節點，app 只用 `weave.need()` 拿到它。

## 2. 契約（`contract/capabilities.toml` 的 `host.actions`）

- `permission = "control"`（控制輸出：會在主機上做事。ask／deny 時整個能力被權限檢查擋下，和別的 control 能力一樣）。
- `spec = { refresh_seconds }`：建議 app 多久重問一次 `list`，也是狀態快取的預設壽命。
- `list() → { actions: list<HostAction>, now }`
- `run(id) → { ok, message, sub?, error? }`
- `HostAction`：`id`（`[a-z0-9-]{1,24}`）、`label`（ASCII 大寫 1–8 字）、`zh?`、`sub?`（ASCII ≤8 字）、`ok`、`runnable`、`confirm?`。

與任務書的差異（有意的）：
- **多一個欄位 `runnable`**：app 需要知道哪些鍵點了會執行、哪些只是顯示鍵；沒有它 app 只能點了再靠 `not_runnable` 錯誤猜，鍵上會閃一次 ERR。
- `ok` 的意思：這次 `sub` 讀得到嗎。沒有設定狀態來源的動作（純顯示或只有 run）恆為 `true`、不帶 `sub`；有狀態來源但這次讀不到才是 `false`（app 畫 `?`）。
- `error` 代碼固定：`unknown_action`、`not_runnable`、`busy`、`timeout`、`exit_code`、`spawn_failed`、`bad_config`。`message` 是白話一句。

安全邊界：**呼叫端只能傳 id**。命令、參數、環境都在主機的設定檔裡，借到這個能力的 app 不能在主機上跑任意東西；沒有設定檔就沒有任何動作。命令的輸出不傳回，只傳設定檔指定的那 ≤8 字 `sub`。

## 3. 提供者核心（`sim/hostactions.py`，純標準函式庫）

### 3.1 設定檔

`~/.config/edgeweave/host-actions.toml`；`EDGEWEAVE_HOST_ACTIONS_CONFIG` 可覆寫。範例 `config/host-actions.example.toml`（逐項中文註解）、host 建議設定 `config/host-actions.local.toml`。

頂層：`refresh_seconds`（預設 30）、`wait_seconds`（預設 3）。每個 `[[action]]`：

| 欄位 | 說明 |
| --- | --- |
| `id`、`label`、`zh?` | 同契約。 |
| `run?` | argv 字串陣列；沒有就是純顯示鍵。**不經 shell**：`;`、`$()`、`*` 都只是 argv 裡的字元。 |
| `status?` | argv；跑完取 stdout 當狀態來源。 |
| `status_builtin?` | 內建來源（目前只有 `usage.ai`），和 `status` 二選一。見 §5。 |
| `status_map?` | `[[action.status_map]]`：`match`（正規表示式）→ `text`（固定的字）。第一個吻合的贏。 |
| `status_regex?` | 從 stdout 抓第一個 group（沒有 group 就用整段吻合）。 |
| `status_scale?` | 抓到的數字乘上這個倍數、四捨五入成整數（`0.45`×100→`45`）。 |
| `sub_prefix?`／`sub_suffix?` | 最多 4 個字元，接在抓到的值前後（`Q`＋`31`、`45`＋`%`）。 |
| `timeout_seconds` | 單一命令的逾時，預設 6、上限 8。 |
| `refresh_seconds?` | 這個動作的狀態快取壽命，預設用頂層的。 |
| `confirm?` | 旗標，原樣傳給 app（v1 app 不理它）。 |

狀態解析順序：`status_map` → `status_regex` → stdout 第一個非空行；再套 `status_scale`、前後綴；最後清成 ASCII（轉大寫、只留 `A–Z 0–9 空格 . _ % + : / ? -`、壓縮空白、截 8 字）。清完是空的或命令失敗（結束碼非 0、逾時、找不到）＝讀不到（`ok=false`）。`status_map` 給的是固定字，不加前後綴。

`wpctl` 的例子不寫死任何東西：`status_map` 把含 `[MUTED]` 的輸出變 `MUTED`；否則 `status_regex = "Volume: ([0-9.]+)"`＋`status_scale = 100`＋`sub_suffix = "%"` 變 `100%`。

**整份驗證，不過就整份拒絕**（`ConfigError`，白話訊息，不部分載入）：id 格式／重複、label 格式、argv 不是非空字串陣列、不認得的欄位（防打錯字）、壞掉的正規表示式、timeout 超過上限、設了解析規則卻沒有 status 命令、status 與 status_builtin 並存。

與任務書的差異（有意的）：
- `timeout_seconds` 預設 6、上限 8（任務書預設 10）。原因：Hub 的 RPC 逾時是 10 秒，`run` 要在它之前回覆；`run` 整體（命令加事後重讀狀態）預算 8 秒。
- 另外加了 `status_scale`、`sub_prefix`／`sub_suffix`、`refresh_seconds`（每動作）、`status_builtin`。前三個讓「一招 regex 做不到」的 wpctl 不用寫死；最後一個見 §5。

### 3.2 執行

- `asyncio.create_subprocess_exec`，`start_new_session=True`，stdin 接 `/dev/null`，stderr 丟掉；run 的 stdout 也丟掉，status 的 stdout 最多讀 64 KB 只在記憶體裡解析。
- 逾時：`os.killpg(SIGKILL)` 砍整個行程群組再 `wait()`，回 `ok=false`、`message="逾時 N 秒"`、`error="timeout"`。
- stdout／stderr 不進 log、不進例外訊息、不回給呼叫端。`message` 只有：「已執行」「逾時 N 秒」「結束碼 N」「還在執行」「找不到或無法執行這個命令」等白話句。
- 同一個 id 同時只跑一個 `run`；再按回 `ok=false`、`busy`。（`status` 的讀取另外序列化，不和 run 搶。）
- run 成功後重跑該動作的 status，回傳「動作做完之後才開始讀」的新 `sub`；預算用完來不及就不帶 `sub`（下一次 list 會有）。

### 3.3 快取與背景更新（照 `sim/usage.py`）

- 每個動作的 `sub` 有快取（`refresh_seconds`）。`list` 把該更新的動作丟到背景跑，**最多等 `wait_seconds`** 就回快取，不卡 Hub；沒讀完的動作這一輪回上一次的結果（從沒讀過是 `ok=false`）。
- 提供者上線時 `start()` 預熱一次，之後由 `list`／`run` 推動，**沒人問就不空轉**（和 usage.ai 不同：usage 有常駐迴圈。
- 沒有設定檔：`list` 回空清單、不猜預設。設定檔有問題：提供者仍然上線（不拖垮同一個節點的 usage.ai 與 raster.text），向 stderr 說一次原因，`list` 回 RPC 錯誤 `bad_config: …`、`run` 回 `ok=false, error=bad_config`。

## 4. 掛載

- `boards/host services.toml`：`[[capability]] id="actions" kind="host.actions"`。
- `sim/node.py`：`HostActions` Provider（`m_list`、`m_run`、`spec_defaults`）；`SimNode(host_actions=Catalog)` 可注入假的設定與假的命令執行（和 `usage=` 一樣）。
- **沙箱**：工作台模擬裝置、vibe 模擬場、deploy 上線前的模擬檢查（`hub/simcheck.py`）、`weave demo` 一律注入 `hostactions.sandbox_catalog()`（固定三個示範動作、假的命令）。這些場合跑的是還沒驗證的 app，不能讓它碰到主機真正的設定檔。只有 `weave sim host services`（操作者明講要起正式服務節點）讀真的設定檔。
- 標籤：`workbench/labels.py`、`hub/deployplan.py`、`cli/describe.py` 補「主機動作」。

## 5. AI 用量鍵的 sub：決定

AI 鍵沒有 run，sub 要是 usage.ai 的用量。三個做法：

1. app 自己讀 `usage.ai` 算 sub——app 得知道「哪個鍵是 AI 鍵」，等於寫死 id，違反「修正要通用」。
2. 提供者用 `status = ["usage tool", …]` 另外跑一次——和 usage.ai 重複打 usage tool／讀 mirror，兩份快取、兩套規則。
3. **採用：動作設定 `status_builtin = "usage.ai"`**。目錄的提供者（同一個節點）向它自己的 usage.ai 來源取現成的快取，取第一個讀得到的額度的百分比（`35%`），和 touch-bar 底線同一個規則。

理由：一件事一個主人（用量只由 usage.ai 算，不重算、不重打）；app 完全通用（只畫 list 給的 sub）；`status_builtin` 是白名單（`sim.hostactions.BUILTINS`），不能被設定檔拿去執行東西；沒有 usage.ai 來源時（例如單元測試的假目錄沒掛）那個鍵的 `ok=false`，畫 `?`，不編數字。

## 6. touch-bar app

Touch Bar v2 不再把整份動作清單排成鍵：情境區放的是目前功能（HOME／HOST，`apps/touch-bar/fn/*.lua`）宣告的模組，動作目錄只用在三個地方——常駐列的靜音鍵（`mute`）、HOST 的 HUB RESTART（`hub-restart`）、HOME 的 AI 小字（`usage` 的 sub）。這三個 id 是 app 與主機設定檔（`config/host-actions.local.toml`）的約定，寫在 `main.lua`／`fn/host.lua` 的常數裡；`ui/` 底下的檔案不認得任何動作 id。

- 之後 `weave.every(spec.refresh_seconds)` 重問並重畫；會深睡的螢幕在「醒了」時，快取超過 `refresh_seconds` 才重問再畫。**list 成功但是空的就是空的**；list 失敗（RPC 錯誤）就當作沒有清單：靜音鍵畫虛線、HUB RESTART 畫「不能用」、AI 畫 `--`，不拿假資料充數（以前的 `settings.actions` 靜態 stand-in 已刪）。`ok=false`（這次讀不到狀態）畫 `?`。
- 點鍵（Lua 的 RPC 是**同步寫法**：`actions:run(id)` 會讓出協程、回覆來了才繼續，期間其他回呼照常跑；沒有 callback，也沒有 `weave.after`，用 `weave.sleep` 當計時）：
  1. 該動作已在執行中就忽略。
  2. 鍵變 run 色（藍）、小字 `...`，立刻重畫。
  3. 能力在、動作 `runnable` → `actions:run(id)`。
  4. 回來後小字顯示結果：`ok` → 回傳的 `sub` 或 `OK`（綠）；失敗（含 RPC 錯誤）→ `ERR`（紅）。完成色停約 1 秒、失敗色停 3 秒。
  5. 之後（期間沒有被別次點擊或實體鍵取代）恢復一般狀態、重新讀資料、重畫。
  - 實體鍵（BOOT）仍然立刻清除結果顏色。
- `confirm`：標了 `confirm` 的動作（`hub-restart`）一律先進第 2 層的滑到底確認（5 秒倒數、放手不到 90% 彈回、取消／逾時／斷線都不執行），確認完成才 `run`。HUB RESTART 另外只能送一次：確認一開就鎖住，送出後一直鎖到主機的能力斷線又回來（或 60 秒逾時），送出失敗則放掉。
- 連不到主機（`host.actions`、`host.status` 的能力都不在線）：情境區換成「NO HUB n MIN／AUTO RETRY HH:MM」加 RETRY NOW，不顯示可能已經過期的數字；靜音與鈴鐺畫虛線，亮度（`display.backlight` 是螢幕節點自己的）照常。HH:MM 是本地時間：用 `usage.ai` 對時（連上時記下，之後用單調時鐘往前推）。

## 7. 正式設定（建議檔，不自動安裝）

安裝是人工的一步：複製到 `~/.config/edgeweave/host-actions.toml`，重啟 host 服務節點（`bin/weave sim host services`）。點它只會重新讀一次狀態。要加執行型動作時標 `confirm`，touch-bar v2 會先要求滑到底確認。

`hub-restart`（`HUB RST`／重啟 Hub，`confirm = true`）是第一個執行型、會中斷服務的動作：argv 是 `systemd-run --user --on-active=2 systemctl --user restart edgeweave-hub`（絕對路徑）。不能直接 `systemctl restart`：Hub 重啟會連這個節點一起斷線，呼叫端收不到回覆；先排一個兩秒後的計時器、命令立刻結束，回覆就先送出去。人工安裝的 `~/.config/edgeweave/host-actions.toml` 要重新複製這份建議設定才有這個動作。touch-bar v2（會處理 `confirm`、只送一次）上線之後才能複製：舊版的 touch-bar 不理 `confirm`，一次點擊就會重啟 Hub。

## 8. 驗收（`tests/test_host_actions.py`、`tests/test_touch_bar.py`）

- 設定驗證：每種不合格都整份拒絕、錯誤訊息白話。
- 逾時砍整個行程群組：真的起一個會生子行程的腳本，逾時後子行程也死了。
- 不經 shell：argv 含 `;` 不會被解析（用真的命令驗證副作用不存在）。
- 同 id 並行擋下；不同 id 不互擋。
- status 的 regex／map／scale／前後綴／清洗；讀不到時 `ok=false`、不帶 sub。
- `list` 不等超過 `wait_seconds`（慢命令；之後的 list 拿到新值）。
- 輸出不外洩：命令的 stdout／stderr 不出現在 list／run 的任何欄位。
- 提供者掛在模擬節點上，經真的 TCP＋BorrowLink＋Hub RPC 走 `list`／`run`。
- touch-bar 在模擬節點＋假設定上跑真的 app：常駐列的 MUTE 看到 `...` 再到結果、失敗顯示 `ERR`、讀不到畫 `?`；HOST 的 HUB RESTART 滑到底確認、只送一次；連不到主機的畫面。
- PNG：`bin/weave` 的 hub／sim／set／shot 起真的行程，臨時 state 在 `/var/tmp`，不碰正式場。

## 9. 沒做／沒驗

- 真機（lcd349 的實際觸控座標、真的 BLE／Wi-Fi 往返時間）沒驗；只有模擬節點。
- 沒有部署到正式 Hub、沒有安裝正式設定檔、沒有對真的 `wpctl` 切換靜音（驗收用假命令；
- `confirm` 旗標 app 不處理；長按／二次點擊留給後續。
- 權限的「先問我」還沒有介面（P1 全自動），`host.actions` 是 control 類，之後接上詢問時會被一起擋。

## 10. 主機資料：`host.status`（touch-bar v2 的 HOST 功能）

兩個唯讀能力（`read` 權限），同樣掛在 host 服務節點上；沒有設定檔，來源固定。

- `host.status.read {} -> { cpu_pct, mem_used_gb, mem_total_gb, power_w?, temp_c?, hub_up_s? }`：全是讀檔（`/proc/stat`、`/proc/meminfo`、`/sys/class/hwmon`），讀不到的欄位省略。`power_w` 是 amdgpu 回報的 SoC 封裝功耗（不是牆上功耗）；`temp_c` 是 k10temp 與 amdgpu 較高的那個；`hub_up_s` 來自 `systemctl --user show edgeweave-hub`（結果快取 30 秒）。沒人問就不做任何事。
- 讀不到才退回命令（只在有 app 來問時，300 秒快取）。命令約 3 秒，60 秒快取、背景更新、`read` 最多等 3 秒就回快取；逾時回上一次的值，從沒讀到過回 `unavailable`。

## 11.

掛在 host 服務節點上（`read` 權限）。

- 開機後第一次讀數只當基準，不通知。
- `list {} -> { items }`：還沒處理的通知（最新的在前、最多 50 則），給 app 連上時補沒收到的。`ack { key } -> { ok }`：info、alert 從清單移除；
- need、failed 的清單讀不到（數字大於 0 卻沒有項目）的那一輪不比也不當基準；第一次清單可信的讀數是靜默的基準。
- Hub 斷線的 alert 不在這裡：host 服務節點離線時它自己也發不了，由 touch-bar 看到節點不在線時自己產生；自己按 HUB RESTART 造成的斷線不發，連線恢復時這則自動消失。
- 合併（同來源同等級 10 秒內）、橫幅、已讀、勿擾都是 app 的事（`apps/touch-bar/ui/notify.lua`）。
- 關屏時緊急通知要點亮螢幕：`display.backlight.wake`（`ScreenWhy` 的 `app`）。
- app 端 `tests/test_touch_bar.py`（`NotifyTests`）。
