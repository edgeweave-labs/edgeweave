# 正式場 Hub（weave hub --production）

SPEC-DEPLOY 第 1 步。正式場是一個和模擬場分開的 Hub：**只跑「已上線」的版本**，狀態存在 repo 以外，重啟後自動接回。
這一步的「真裝置」用模擬節點（Python）與 Linux 版 C 節點（`build/fw/edgeweave-node-host`）代替，兩者都不是真機；
介面與證據裡一律標明節點種類，**模擬或主機版的結果不能當真機的結果**。

## 起來

```
bin/weave hub --production [--state-dir DIR] [--workspace DIR] [--listen-lan 位址:port --secrets 檔]
bin/weave sim <board> --name <節點> --hub-file <狀態目錄>/hub.json     # 假節點連上來（本機、token）
bin/weave deploy …                                                       # 見下
```

- 狀態目錄：`--state-dir`，或環境變數 `EDGEWEAVE_STATE_DIR`，預設 `~/.local/state/edgeweave/`。一個狀態目錄同時只能有一個正式場（`hub.lock`）。
- app 只有兩種來源：工作區（`edgeweave.toml` 的 `workspace`，見 `docs/configuration.md`；裡面每個 app 是自己的 git repo，`app.toml` 在 repo 根目錄）和這個 repo 的 `examples/`（範例，跟著平台的版本走）。同名 app 取工作區的；清單與 `deploy status` 都標出每個 app 來自哪裡。版本＝app 自己 repo 的 commit。
- `--workspace DIR`：這次改用另一個工作區（沒給就用設定檔的 `workspace`）。外掛不帶 app。
- 只聽 `127.0.0.1`（port 自動分配，寫在 `<state>/hub.json`，0600）；區網監聽沿用 `--listen-lan`（HMAC 認證，見 `docs/auth.md`），預設關。
- 正式場不跑開發目錄裡的 app，也沒有「存檔就重跑」。

## 狀態目錄

```
<state>/state.json          唯一的狀態檔（原子寫入）：deployments、nodes
<state>/hub.lock            單一實例鎖
<state>/hub.json            這次執行的連線資訊（port、token、pid；結束時刪除）
<state>/versions/<app>/<sha>/   上線的版本：從 git commit 取出的 app 內容（工作區的 app：自己 repo 的根目錄；範例：平台 repo 的 examples/<app>/）（shots、design、fixtures、tests 不取）
<state>/evidence/<app>/     從節點讀回的畫面 PNG（<短 sha>-<節點>.png）
<state>/checks/<key>.json   模擬檢查的結果（同一版、同規格、同設定不重跑）
<state>/logs/trace-*.jsonl  這次執行的 trace（保留最近 7 份）
```

`state.json` 裡：

- `deployments.<app>`：`version`（完整 sha）、`targets`（節點名稱清單）、`state`（active／stopped／faulted）、`fault`、`settings`（覆寫值）、
  `approved_permissions`、`permissions`（這一版用到的類別）、`history`（最近的上線／回退／被取代紀錄，新的在前）、
  `evidence`（每台最後一次讀回的畫面）、`last_update`、`sim_check`。
- `nodes.<節點>`：`kind`（fw-host／device，登記過才有）、`board`、`caps`（上次宣告的能力，睡覺中的節點靠它判斷符不符合）、
  `boot_id`、`last_seen`、`next_wake_at`／`hint_at`／`hint_seconds`（會睡覺的節點下次預計醒來）。
- 壞掉的狀態檔不會被默默重建（那會讓線上的東西全部消失）：直接報錯，先備份再處理。

## 版本

- 版本＝git commit。預設上線「最近一次動過這個 app 的 commit」（工作區的 app 就是它自己 repo 的最新 commit；範例只算動過 `examples/<app>/` 的 commit）；`--version` 可指定任何 commit。
- 用 `git archive` 取出，不動工作目錄與索引；工作目錄有還沒 commit 的改動時會提醒「它們不會上線」。
- 每個小專案保留最近 5 個上線過的版本（可用 `Deployer(keep_versions=…)` 調）；回到上一版不重新跑模擬檢查。
- 狀態目錄裡的版本資料夾不見了，重啟時會從 git 再取一次；連 commit 都不在了就標為故障並說明原因。

## 上線前檢查

`weave deploy check <app> --to <節點>`（`deploy` 也會先做同樣的檢查）：

1. 版本存在、`app.toml` 合法、`id` 等於資料夾名稱。
2. **裝置符不符合**：每台裝置回報 `fits` 與 `reasons`。規則：每個必要且 `count = "all"` 的需求（例如螢幕）這台自己要有；
   至少有一個需求是這台供應得了的。`count = "one"` 的需求（用量、溫度計…）優先用這台的，沒有就向能力池借別台的。
3. **必要能力齊全**：必要的 `count = "one"` 需求整個正式場找不到提供者就擋下。
4. **佔用**：一台裝置的「控制輸出」類能力（螢幕、LED、喇叭、睡眠控制）同時只給一個小專案；已被別人用就回報 `conflicts`（現在是誰在用），
   帶 `--replace` 才取代（被取代者從上線清單拿掉這台，沒有裝置了就停止）。讀數據的能力不獨佔。故障的小專案仍佔著（畫面還是它的）；停止的不佔。
5. **權限四類**：第一次上線列出用到哪幾類並記錄；之後的版本多用一類就回 `needs_confirm`，要 `--confirm <類別>` 才放行。
6. **模擬檢查**：在另一個只存在幾秒的 Hub 上，用同板子、同螢幕規格（會深睡的目標用會深睡的模擬節點並讓它醒來一次）的模擬節點，
   以虛擬時鐘跑這一版；借來的能力（用量、中文排版）由替身提供者補上（用量用內建的假資料）。有 `app_error`、非正常結束、被拒絕的畫面就擋下。
   沒跑過就自動跑一次，同一版同規格同設定的結果會重用（`--recheck` 強制重跑）。**這是模擬結果，不是真機結果**；
   沒看到任何畫面輸出只是警告（小專案可能在等資料）。

## 上線之後

- 小專案獨立執行（一個行程），出錯不影響別的。**連續 3 次出錯**（執行錯誤、畫面被拒絕；成功畫出一張就歸零）、載入就出錯、或行程被殺掉，
  就停掉它、標為 `faulted`、保留裝置上最後一張正確的畫面。**不自動重啟**；人按 `weave deploy retry`。
- 會睡覺的節點：上線時它在睡 → `waiting_wake`（有上次的睡眠提示就顯示預計醒來時間，沒有就說「醒來時間還不知道」）；
  它醒來後（`woke`）小專案畫出第一張 → `running`，並依 `next_wake_seconds` 更新預計下次醒來。`link` 標出 sleeping／overdue（過了預期時間）／
  lost（超過預期的兩倍）。有新的目標節點出現（例如剛醒來）就重綁一次。
- 證據：第一次畫出之後從節點即時讀回畫面（`display.scene.snapshot`）：`node_id`、`boot_id`、像素 sha256（並與能力池核對身分），存成 PNG。
  會深睡的節點第一次醒來時 Hub 會請它多醒著幾秒（`node.sleep.hold`）好讀回；做不到就如實標 `readback: unavailable` 與原因。
  `weave deploy status --readback` 會對在線的螢幕重新讀回。
- 設定覆寫：`weave deploy set <app> 鍵=值`：只能覆寫這一版有的鍵、型別要相同；不產生新版本，覆寫在換版本後仍保留。

## 對外介面

契約的 `hub.deploy`（`contract/capabilities.toml`）：RPC 的 `to` 是 Hub、`cap` 寫 `deploy`，方法 `nodes`、`versions`、`check`、`deploy`、`rollback`、
`stop`、`retry`、`set_settings`、`register_node`、`status`、`evidence`（某台裝置上最後一次讀回的畫面 PNG，base64，給工作台顯示）。`versions` 的每個版本多一個 `same_content`（會上線的內容和線上一樣，例如 vibe「回到這一版」產生的新 commit）。`weave deploy` 與之後工作台的「裝到裝置」呼叫同一組。
被拒絕不是 RPC 錯誤：`ok = false` 加 `code`（`no_such_app`／`bad_version`／`blocked`／`conflict`／`needs_confirm`／`sim_failed`／`no_previous`／`not_deployed`／
`bad_settings`／`bad_node`）、`message`、`reasons`。權限：除 `nodes`／`versions`／`check`／`status` 外都過「控制輸出」檢查點。

## 我的裝置（`hub.devices`）

契約的 `hub.devices`（`hub/devices.py`，`weave hub --production` 掛上）：RPC 的 `to` 是 Hub、`cap` 寫 `devices`，方法 `list`、`rename`、`remove`、`restore`。
工作台的「裝置」頁、`weave device list|show|rename|remove|undo-remove` 呼叫同一組。它沒有自己的登記表，用的就是上面那份狀態檔裡每台裝置的紀錄：

- `list`：Hub 知道的每台裝置（含睡覺中、離線的）：id、改過的名字（`label`）、型號、種類、線上／睡眠中（下次醒來）／離線、最近一次電量、韌體版本（線上時問
  `sys.firmware.status` 並記住）、裝在它上面的 App（`app_version` 是 `app.toml` 的 `version`，沒寫就是 null；`deployed_at` 是裝上去的時間）、能不能移除與不能的原因；
  另外列出最近移除、還能復原的裝置。
- `rename`：只改給人看的名字（1–40 字，不能和別台的名字或 id 重複；留空＝還原）。裝置自己的 id 不變，因為綁定、排程、上線紀錄都用它。
- `remove`：把這台的紀錄（宣告、上次看到的時間、睡眠提示、穩定度紀錄 `<state>/nodes/<id>/`）收進狀態檔的 `removed_nodes` 與 `<state>/nodes-removed/<id>/`，**保留 30 天**，
  期間用 `restore` 一切放回原樣（裝置在這段時間重新連上來的話，合併起來，它告訴我們的新資料優先）；過期就真的刪掉（Hub 啟動時、`list` 時、每次移除時檢查）。
  現在在線上、還是某個 App 的安裝目標、或有螢幕排程的裝置不能移除（`ok = false`，`code` 是 `online`／`in_use`／`scheduled`）。
- 回覆帶穩定的 `code`（`no_such_device`／`bad_name`／`name_taken`／`not_removed`…）和英文 `message`；工作台與指令列各自用 `code` 翻成當下語言的白話。
- 權限：`list` 唯讀，其他三個過「控制輸出」檢查點。

## 之後怎麼常駐（還沒做，要走 主機的流程）

`docs/weave-hub.service.example` 是 systemd user unit 範本。照 owner 的規矩，常駐服務登記到 主機的服務登錄
（unit 與設定放它的 `deploy/` ＋ registry，不手放到 `/etc` 或 `~/.config/systemd`），開機自動啟動、當掉自動重啟、狀態目錄納入既有的備份。
這個 repo 不安裝、不啟動它；那是 SPEC-DEPLOY「做的順序」第 4 步。登記時要決定：固定版本的副本放哪、`--listen-lan` 的位址、金鑰檔、狀態目錄。

## 工作台的「裝到裝置」（第 2 步）

`bin/weave --hub-file <狀態目錄>/hub.json ui` 把工作台接到正式場上（接的是普通模擬場時，「裝到裝置」整組停用並說明原因）。
工作台只走上面的 hub.deploy：小專案頁與 vibe 頁的「裝到裝置」（選版本、選裝置、不符合與被佔用的原因、取代與權限確認、進度、讀回的畫面）、
線上狀態（是否和 vibe 現在這一版相同、每台最後更新與讀回、故障標紅與重試、回到上一版、停止）、首頁裝置卡片（跑哪個小專案哪一版、下次醒來）、
vibe 每個版本卡的捷徑。模擬檢查沒過是 Hub 擋下的，工作台只能「再檢查一次」，不能放行。介面測試見 `tests/test_workbench_deploy.py`，
驗收截圖在 `workbench/shots/deploy-*.png`（場地：`tests/accept_deploy_ui.py`）。

## 這一步還沒做

- 真機的 `weave device adopt`、韌體更新（第 3 步）；服務登記與常駐（第 4 步）。
- 真機：沒有任何一項是在真機上驗證的。深睡的 C 節點是 Linux 版（不真的睡）；Python 模擬節點的睡眠也只是回傳數字。
- 平台本身的升級（切換固定版本的副本、起不來退回）。
