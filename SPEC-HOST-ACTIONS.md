# SPEC-HOST-ACTIONS：主機動作目錄（host.actions）

狀態：實作完成，模擬驗證完成；真機與正式場未驗。

## 1. 要解決什麼

觸控鍵、按鈕列這類 app 的鍵，原本只能是 `app.toml [settings]` 裡的靜態清單：狀態是假的，點了只反白。
目標：鍵由主機的「動作目錄」決定，點了真的在主機上做事，狀態（某個佇列的長度、靜音與否…）是即時讀到的。

依 AGENTS.md 的規則，這是一個新的**能力**（種類、方法、型別只在 `contract/capabilities.toml` 定義），提供者放在主機服務節點（`boards/host-services.toml`），app 只用 `weave.need()` 拿到它。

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

`~/.config/edgeweave/host-actions.toml`；`EDGEWEAVE_HOST_ACTIONS_CONFIG` 可覆寫。範例 `config/host-actions.example.toml`（逐項中文註解）。外掛可以帶自己的設定範例（`config/`）。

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

### 3.3 快取與背景更新

- 每個動作的 `sub` 有快取（`refresh_seconds`）。`list` 把該更新的動作丟到背景跑，**最多等 `wait_seconds`** 就回快取，不卡 Hub；沒讀完的動作這一輪回上一次的結果（從沒讀過是 `ok=false`）。
- 提供者上線時 `start()` 預熱一次，之後由 `list`／`run` 推動，**沒人問就不空轉**（這裡的命令可能要好幾秒、吃 CPU，沒有 app 在看時不該一直跑）。
- 沒有設定檔：`list` 回空清單、不猜預設。設定檔有問題：提供者仍然上線（不拖垮同一個節點的其他能力），向 stderr 說一次原因，`list` 回 RPC 錯誤 `bad_config: …`、`run` 回 `ok=false, error=bad_config`。

## 4. 掛載

- `boards/host-services.toml`：`[[capability]] id="actions" kind="host.actions"`。
- `sim/node.py`：`HostActions` Provider（`m_list`、`m_run`、`spec_defaults`）；`SimNode(host_actions=Catalog)` 可注入假的設定與假的命令執行。
- **沙箱**：工作台模擬裝置、vibe 模擬場、deploy 上線前的模擬檢查（`hub/simcheck.py`）、`weave demo` 一律用 `SimNode(sandbox=True)`：動作目錄是 `hostactions.sandbox_catalog()`（固定的示範動作、假的命令）。這些場合跑的是還沒驗證的 app，不能讓它碰到主機真正的設定檔。只有 `weave sim host-services`（操作者明講要起正式服務節點）讀真的設定檔。
- **外掛的狀態來源**：設定檔的動作可以用 `status_builtin = "<名稱>"`（小寫名稱，例如 `vendor.source`）向同一個節點上的外掛提供者要狀態：提供者實作 `status_builtins()`（回 `{名稱: async callable}`），沙箱裡可再用 `sandbox_host_actions()` 補示範動作與假命令。沒有提供者認領的名稱讀不到（`ok＝false`）。
- 標籤：`workbench/labels.py`、`hub/deployplan.py`、`cli/describe.py` 補「主機動作」。
