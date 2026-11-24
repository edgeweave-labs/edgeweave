# Metalio E-Ink 4：還沒做的功能（可以撿的工作清單）

最後更新：2026-11-24。這份是 Metalio PDA 的待辦總表，給各個 agent 撿工作用。規格與設計的出處：

- 決策：`SPEC-METALIO.md`（§5 分塊、§9 未定、§11 owner 追加）
- 介面：`docs/design/metalio-ui.md`
- 電源：`docs/design/metalio-power.md`
- 硬體：`firmware/idf/metalio/components/metalio_board/SOURCE.md`（和原廠的每一處差異都要記在這裡）

## 怎麼撿

1. 挑一項「可撿」的，把它的「狀態」改成 `進行中（分支名）`，先 commit 這一行，再開工。
   標了「進行中」或「主控」的不要撿。
2. 從 main 開 worktree 和分支，分支名用表格裡建議的名字。
3. 做完要過這四項：
   - `make` 之後 `make test`
   - `make check-clean`（不准寫私人主機名、IP、email，一律寫「主機」；私人字詞清單在 repo 外面，見 configuration.md 的 clean_deny）
   - `make check-docs`
   - `python3 -m unittest tests.test_docs`

   動到韌體的話，還要 `bin/weave device build metalio --test-values --fw-version v0.0.0-test` 建得起來。
4. 用 noreply 身分 commit：`git -c user.name=edgeweave-labs -c user.email=319481507+edgeweave-labs@users.noreply.github.com commit`。
   訊息寫繁體中文，不要加 Claude 署名。
5. 做完把狀態改成 `待合併（分支名）`，**不要自己合併、不要 push、不要燒錄、不要發 OTA、不要重啟服務**。
   合併、上機和真機驗證由 Metalio 主控（maintainer 的 Metalio session）負責。

## 共同規矩（owner 定的，違反就退件）

- **架構要乾淨，不准打補丁。**
  - 根因修在擁有那件事的那一層，一個狀態只有一個主人。
  - 取代舊機制時，同一個變更就刪掉舊的。
  - 回報附「架構」一段：誰擁有新東西、刪了什麼。
- **介面工作照 `docs/design/metalio-design-direction.md`**（UI work follows docs/design/metalio-design-direction.md）：視覺語言、文案規則、結構、圖示、畫布每張畫板的現況都在那一頁；只照已確認的畫板做，新畫面先給主控放上畫布。
- **畫面上不寫說明和但書。**
  - 只留標題、資料、操作標籤；空狀態最多一句短的。
  - 理由和原理寫進 `docs/design/`。
- **規格與文件的語言：**
  - `docs/` 底下的正文寫英文，畫面字串放在行內 code。這份清單和 `docs/metalio-*` 是例外。
- **板子層照抄原廠**，每處差異記進 `SOURCE.md` 的編號清單和「未驗證」清單。
- **介面先上設計畫布給 owner 看**，再實作。系統 app 一律是 Lua app，放在 `firmware/sysapps/`。
- **App 只能用 OS API**（`docs/reference/app-api.md`，API-1 已完成）：能力、`weave.ui` 零件庫、`app.toml`；不准碰這些以外的系統內部。寫法看 `docs/guides/write-an-app.md` 與範例 `examples/metalio-brief`。
- **SDK 拆分**：之後 `contract/`、`runtime/`、`scene/`、`firmware/`、`boards/` 會搬到 `~/Projects/edgeweave-sdk`。
  切換日由 maintainer 事先公告，切換後韌體的分支改在那個 repo 開。

## 進行中（不要撿）

| 代號 | 內容 | 狀態 |
|---|---|---|
| LOCK-1 | 睡眠中一次拖滑桿就解鎖；當機原因存下來、下次上線回報；插 USB 卻判斷沒電（VBUS）；深睡醒來和當機重開都要先回鎖定畫面 | 主控（`fix/metalio-lock-wake`） |
| EPD-1 | 智慧殘影清除：每格累積殘影量，取代固定次數；全刷跟著大範圍的畫面更新一起做，不再單獨全刷 | 主控（`feat/metalio-smart-refresh`） |
| API-1 | OS API 補齊、寫乾淨：狀態列、按鍵、網路、儲存、通知、計時、生命週期事件，加 app 開發文件與範例 app | 已合併（11bcdc4） |

## 可撿

### 電源（照 `docs/design/metalio-power.md` 的分階段做，每一階段都要真機數字驗過才做下一階段）

| 代號 | 內容 | 依賴 | 建議分支 | 狀態 |
|---|---|---|---|---|
| PWR-2 | 鎖定畫面時鐘每分鐘更新（T0），並且鎖定畫面盡量用區域刷新（owner 2026-11-24）：進待機、時鐘、解鎖回原頁都走局部，只有殘影債超過硬門檻才整頁；鎖定時除了滑桿與電源鍵，其他觸控與按鍵（底部三個觸控鍵、側上鍵、音量鍵）一律不反應、不刷新（owner 2026-11-24） | EPD-1、LOCK-1（已合併） | `feat/metalio-minute-clock` | 待合併（feat/metalio-minute-clock） |
| PWR-3 | 同步政策 | PWR-2 | `feat/metalio-sync-policy` | 待合併（feat/metalio-sync-policy） |
| PWR-4 | 功耗自動優化（SPEC §11-11） | PWR-3 | `feat/metalio-auto-power` | 可撿（依賴完成後） |

- **PWR-2 細節**
  - 系統層用 C 只畫時間那一塊，不跑 Lua、不開無線。
  - 計時器對齊整分。
  - 等電子紙 BUSY 時 CPU 去睡。
  - 不另設每小時清殘影：鎖定畫面的更新是「ambient」提示，只有碰到的格子殘影債到硬門檻才整頁（EPD-1 的機制）。
  - 待機 app 不再自己畫時間。
- **PWR-3 細節**
  - 設定 › 省電 加「同步：即時／每 15 分鐘／每小時」。
  - 鎖定畫面的連線狀態改成「最後同步 hh:mm」。
  - OTA 只在電量 > 30% 或插電時做。
  - 深睡只在電量 < 15% 或閒置 > 8 小時。
  - 照原廠，最後一次輸入 30 秒後關 Wi-Fi，要用時再連。**這一項沒做**（見 `metalio-power.md`「Phase 3 as built」）：需要使用中也有一套同步窗口狀態機、「前景需要連線」的輸入，而且主機會看到裝置每閒置 30 秒就離線；留給之後獨立的項目。
  - 已完成：同步頻率（即時／每 15 分鐘／每小時，預設每 15 分鐘）、鎖定畫面的「同步 hh:mm」、OTA 電量閘門（裝置端拒絕，主機當作晚點再推）、深睡只在電量 < 15% 或鎖定 > 8 小時（先顯示 `--:--`）；30 分鐘深睡已刪除。
- **PWR-4 細節**
  - 待機時間、同步間隔依使用紀錄自己調。
  - 依電量分段。
  - 耗電帳：誰喚醒、誰刷新、無線電開多久。
  - App 在 `app.toml` 宣告 `[refresh]`。

### App 與資料（SPEC §5 M3）

| 代號 | 內容 | 依賴 | 建議分支 | 狀態 |
|---|---|---|---|---|
| APP-1 | 從 SD 卡載入 App（`/sdcard/apps/<id>/`），和系統 app 同一套載入器；SD 上同名的新版優先；拿掉 SD 照常開機 | API-1 | `feat/metalio-sd-apps` | 待合併（feat/metalio-sd-apps）：SD 卡與內建儲存的 `apps/<id>/` 用同一支解析器載入；同名比 `version`（新的贏，一樣新 SD 贏，外部的比內建新才蓋過）；拔卡照常開機；`weave app pack`。設計見 `docs/design/metalio-apps.md`；SD 上的 `weave.store`（APP-2 剩下的）沒有搬，仍在 sys 分區 |
| APP-2 | `weave.store`：每個 App 自己的持久資料（存在 sys 分區或 SD），有大小上限；App 移除時一起清 | API-1 | `feat/metalio-app-store` | 待合併（feat/metalio-app-api，API-1 一起做完：sys 分區、每個 App 16 KB、一輪寫一次、`ew_system_app_removed` 清除）；SD 上的存放等 APP-1 |
| APP-3 | Hub 推送安裝、更新、退回 App；App 身分登記與權限（連網路、發通知、控制其他裝置，照「自動／先問我」） | APP-1 | `feat/metalio-app-install` | 待合併（feat/metalio-app-install，接在 feat/metalio-sd-apps 之後）：主機推送安裝、更新、退回、移除（SD 卡或內建儲存，預設 SD、SD 不在才退回內建）；Hub 只記裝置回報的事實（`device_apps`）；權限類別（連網路、發通知、控制其他裝置）在安裝時選 自動／先問我／不允許；契約 `sys.install`（裝置）與 `hub.apps`（主機：目錄、讀回、安裝、移除、退回，商店 App 與個人助理直接用）。設計見 `docs/design/metalio-apps.md`。商店畫面沒做（APP-STORE） |
| APP-REMOTE | 裝置上的 App 用得到主機的能力（SPEC §4.1-2 的 Hub 那一半）：`ew_remote_source` 的 bind／call／subscribe 接上 BorrowLink 到 Hub，app 身分（id、version、contract_version）隨綁定送出，權限以 app 為單位；連不到 Hub 時回離線、回來發重新連上事件。商店 App 呼叫 `hub.apps` 靠這一項 | APP-3 | `feat/metalio-remote-caps` | 待合併（feat/metalio-remote-caps）：裝置上的 App 經 Hub 綁定（`hub.bind`，規則只在 `hub/binding.py`，本機提供者優先）、呼叫與訂閱別的節點與 Hub 的能力（`hub.apps` 由 Hub 借給 App）；App 身分隨綁定與呼叫送出，權限以 App 為單位（`DeviceBinder.check`，答案仍存在裝置上）；連不到 Hub 回離線、回來重新綁定並收到 `cap:on_link`。商店 App 呼叫 `hub.apps` 的路已通（端到端測試用真的 Hub 與裝置系統層）。設計見 `docs/design/metalio-remote.md`；真機還沒驗 |
| SYS-RES | 系統資源的讀取 API（給資源管理器用，只讀）：每個儲存（SD、內建）的已用／總量；每個 App 的空間（程式＋`weave.store` 資料）、位置、Lua 記憶體最高用量；內部 RAM 與 PSRAM 剩餘與最低；開機時間、24 小時重開次數；電源紀錄（24 小時電量曲線、每小時耗電、睡著比例、醒著時間分 T0–T3、喚醒次數、刷新次數、Wi-Fi 開著時間）。資料的主人沿用現有的（電源紀錄、health、appcat），不另存一份 | APP-3 | `feat/metalio-sys-resources` | 待合併（feat/metalio-sys-resources）：全部走既有的 `sys.status`（新增 `storage`、`power` 兩個方法與 `get` 的選用欄位）、`sys.apps.list(true)`（每個 App 的位置、程式與資料大小、Lua 最高用量）、`sys.app.get`（前景 App 自己的 Lua 記憶體），權限同 `sys.status`（只讀、不問）。24 小時電源帳由系統層 `powerlog.c` 記（讀電源紀錄 `woke.power` 同一組計數的每小時差，存內建儲存、每小時一次），App 層的大小由 `resources.c` 在 ui task 空檔背景量、快取。`PowerRecord` 多選用的 `wakes`、`wifi_ms`（先更新 Hub 再更新韌體）。「每個 App 的喚醒次數」沒有紀錄，不提供。設計見 `docs/design/metalio-power.md`、`docs/design/metalio-apps.md`，用法見 `docs/reference/app-api.md`「Resources」；真機還沒驗 |
| APP-RES | 資源管理器 App（owner 2026-11-25，第一個商店 App）：一般 App，放工作區、從商店／`weave app install` 裝；三頁 總覽｜App｜耗電，畫布 `Res`／`ResApps`／`ResPower`；只讀 | SYS-RES | 工作區 App repo `resources` | 等畫布確認＋SYS-RES |
| APP-STORE | 商店 App（owner 2026-11-24，SPEC §11-12）：在裝置上瀏覽主機提供的 App、安裝／更新／移除／退回；介面要先上畫布 | APP-3 | `feat/metalio-store` | 等 APP-3、APP-REMOTE 真機打通（owner 2026-11-24：先確保安裝、App 架構、系統 API 都打通）；畫布 `Store`／`StoreDetail`／`StoreInstall` owner 2026-11-25 確認「夠用」 |

| ICON-1 | App 圖示的正式美術：設計畫布的 `AppIcons` 畫板在畫；畫好之後換掉 `firmware/sysapps/*/icon.png`（現在是照同一套規則畫的暫用圖示：48×48、1 bit，`tools/appicon.py placeholder`） | — | 不開分支，由主控換檔 | 等設計畫布（owner 設計，只讀） |

### 網路（SPEC §5 M5、M6）

| 代號 | 內容 | 依賴 | 建議分支 | 狀態 |
|---|---|---|---|---|
| NET-1 | 4G（NT26 模組）：netif、Wi-Fi 不在時才開、被拒註冊時退避；eSIM 唯讀檢查；`net.status` | — | `feat/metalio-4g` | 可撿 |
| NET-2 | 借網路，上游部分：BorrowLink 的 GATT adapter 和 HTTP profile，在 BorrowLink 自己的 repo 做 | — | BorrowLink repo 自己的分支 | 可撿 |
| NET-3 | 借網路，平台部分：`net.http` 提供者的順序（Wi-Fi → 4G → 借網路）、Linux Host 互通 | NET-2、API-1 | `feat/metalio-borrow-net` | 可撿（依賴完成後） |

- **NET-1 細節**
  - 板子事實照原廠和 `boards/metalio-e-ink4.toml`。
  - 卡槽目前是大陸卡，在台灣連不上，所以要能顯示「已停用」。
- **NET-2 細節**
  - 純 C，主機上可以測。
  - 照 BorrowLink 的 `docs/PROTOCOL.md`。

### 功能 App（介面以設計畫布為準；畫布上沒有的先畫上去給 owner 看）

| 代號 | 內容 | 依賴 | 建議分支 | 狀態 |
|---|---|---|---|---|
| PIM-0 | 先寫 SPEC-PIM：行程、待辦、記事的資料來源、同步方式、要不要能在 PDA 上新增 | — | 規格，不開分支 | 需要 owner 決定方向，先問主控 |
| PIM-1 | 行程 App（畫布 Agenda）、首頁小工具 | PIM-0、API-1 | `feat/metalio-agenda` | 等 PIM-0 |
| PIM-2 | 待辦 App（畫布 Todo）、首頁小工具 | PIM-0、API-1 | `feat/metalio-todo` | 等 PIM-0 |
| PIM-3 | 記事 App（畫布 Notes），只讀 | PIM-0、API-1 | `feat/metalio-notes` | 等 PIM-0 |
| APP-HOST | 主機狀態 App（畫布上的主機狀態那張）、首頁小工具；資料走主機上的遠端 App 或 `host.status` | API-1 | `feat/metalio-host-status-app` | 可撿（依賴完成後） |
| APP-DEV | 裝置 App（SPEC §11-7、畫布 Devices） | API-1 | `feat/metalio-devices-app` | 可撿（依賴完成後） |
| APP-NOTIFY | 通知來源（SPEC §11-6） | API-1 | `feat/metalio-notify-sources` | 可撿（依賴完成後） |
| APP-READ | 閱讀（SPEC §11-3），優先度低 | APP-2 | `feat/metalio-reader` | 可撿（依賴完成後） |
| APP-TODAY | 「今天」App（畫布 Today）：首頁最上面整排小工具顯示日期＋天氣（天氣來自主機的 HA 預報），點進去看今天和接下來幾天；首頁本身不再自己畫日期（同一個變更拿掉） | API-1 | `feat/metalio-today-app` | 可撿（依賴完成後） |
| APP-ASSIST | 個人助理 App（id `assistant`，側上鍵打開）；owner 2026-11-24 預期：可以透過個人助理 vibe 出 App（vibe 完經商店安裝，見 APP-STORE） | APP-STORE | — | 等 owner（owner：先做商店，這項晚點） |

- **APP-STORE 細節**（決策在 SPEC §11-12）
  - 商店是系統 app（`firmware/sysapps/appstore`，id `appstore`，避免和 `weave.store` 混淆），出現在 App 面板；只是主機目錄的介面，**目錄與安裝都歸主機**，裝置不自己判斷版本。
  - 列表來源＝主機的 App 來源（範例、工作區、外掛的 App 來源），由主機依這台的板子與能力篩掉裝不了的；每項：圖示、名稱、`app.toml` 的一句說明、狀態（未安裝／已安裝／有更新）。
  - 詳情頁：說明、版本時間、要的權限（連網路、發通知、控制其他裝置）、`安裝`／`更新`／`移除`／`退回上一版`；安裝時照「自動／先問我」在裝置上問。
  - 安裝、更新、退回一律走 APP-3 的推送安裝，不另開一條路；裝置經新的契約方法向主機要目錄、送安裝請求（方法定義在 `contract/capabilities.toml`）。
  - 裝到哪裡（owner 2026-11-24）：安裝時選「SD 卡」（預設）或「內建」；沒插卡時 SD 灰掉、自動選內建，空間不夠的那邊灰掉。APP-3 的安裝請求帶 `target`（`sd`／`internal`），裝置回報已安裝清單時帶各 App 的位置。
  - 開工前提（owner 2026-11-24）：APP-1、APP-3 先在真機打通——主機推一個非內建的 App 到 SD 與內建各一次、開得起來、更新、退回、移除都過，App 只用 `docs/reference/app-api.md` 的 API——才開始做商店畫面。
  - 系統 app 不列、不能移除；主機離線時只顯示一句短的空狀態，已裝的 App 不受影響。
  - 給 APP-ASSIST 預留（這次不做）：個人助理 vibe 出來的 App 進工作區就自動出現在商店（新版本＝有更新），助理之後呼叫同一組安裝方法，不另開通道。
- **APP-DEV 細節**
  - 列出能力池的所有節點（在線、在睡）。
  - 依節點宣告的能力自動產生操作，不為每種裝置另寫。
  - 顯示「附近有新裝置想加入」。
- **API-1 留給後面項目的接口**
  - NET-1、NET-3：平台的 `ew_status` 有 `cellular`、`borrowed`，`ew_system_link_changed` 通知變化；`net.http` 的來源就是 `ew_sysplat.http`（現在只有 Wi-Fi），順序在平台層換，app 不變。
  - PWR-3（已完成）：「何時該同步」只在 `firmware/ew_system/power_policy.c` 的 `ew_power_sync_due`（週期來自設定「同步」）；`prov_net.c` 的 `window_open` 只管使用中的 app 請求；鎖定時窗口結束走 `ew_system_lock_redraw`，net.http 窗口結束呼叫 `ew_system_sync_done`。
  - PWR-4：`app.toml` 的 `[refresh]` 已讀進來、存在 `ew_app_def`（`sys.app.get` 讀得回）。
  - APP-1、APP-3：權限預設（非系統 app 先問我）與詢問頁已有；App 移除呼叫 `ew_system_app_removed`。
- **APP-NOTIFY 細節**
  - 通知來源走能力，不寫死。
  - 只有「需要決定」會震動，要先接上震動（haptic）能力。
- **APP-READ 細節**
  - 流程：手機分享網址 → 主機抽出正文、分好頁 → 推到 SD → 閱讀 App。
  - 分頁排版用系統內建的 C 引擎，是新的能力。

### 系統與底層

| 代號 | 內容 | 依賴 | 建議分支 | 狀態 |
|---|---|---|---|---|
| SET-1 | 設定拆成「本機」與「主機」兩組（owner 2026-11-24）：本機＝網路、按鍵、顯示、省電、本機 App 與權限、關於本機；主機＝連線與同步頻率、主機推送的更新、主機來的通知、主機上的 App、配對與解除配對；介面以畫布 Settings／SetHost 為準；按鍵頁的裝置圖照實機比例重畫（寬高比約 0.59），1／2／3 標在裝置外框底下、4–7 標在右側外面（owner 2026-11-24，畫布 SetKeys；**按鍵頁裝置圖這一部分已完成**：`fix/metalio-keys-diagram`，參考圖 `docs/design/metalio-ui/v0.2.17/settings-keys.png`）；本機那組（含現在的「系統與更新」）不得出現任何主機狀態——列表副標的「已連上主機／主機離線」與系統頁的「主機」列都移到主機那組 | 畫布確認 | `feat/metalio-settings-split` | 主控（畫布確認後） |
| SYS-1 | 中文字型擴充（SPEC §5 M4 剩下的部分）：SD 字型加上 sys 分區備用字型；缺字時有退路 | APP-1 | `feat/metalio-sd-fonts` | 可撿（依賴完成後） |
| SYS-2 | 選用周邊的守門測試（SPEC §11-1）：拿掉 4G、SD 時照常開機，對應能力不出現；`contract_version` 寫進 app.toml 和節點宣告，不認識的方法回「不支援」 | — | `feat/metalio-optional-periph` | 可撿 |
| SYS-3 | 「本機」小工具的電量和狀態列不一致（實機 84% 對 86%）：兩邊應該讀同一個來源 | — | `fix/metalio-battery-source` | 可撿 |
| SYS-4 | `weave device health` 把 panic 記在回滾後的版本上，應該記當機當時跑的版本 | — | `fix/health-panic-version` | 可撿 |
| SYS-5 | `.agents/skills/weave-device/SKILL.md` 第 21 行過時，跟現在的 reset／flash 流程對不上 | — | `fix/weave-device-skill` | 可撿 |
| SYS-6 | `tests/test_deploy_wake_evidence.py` 的模擬節點要在收到 `node.sleep.settled` 後去睡，才測得到 settle 會不會搶在證據讀回之前（E1002 重建韌體前必須先做） | — | `fix/sim-settled-sleep` | 可撿 |

### 只有主控能做的（要碰真機或 USB）

- **KEYS-ORDER**：**已完成（2026-11-24 真機）**。x＝400 是中鍵（上一頁）、x＝240 是右鍵（下一頁）；原廠說明圖是對的，`config.h` 的註解相反（SOURCE.md 偏差 56）。
- **EPD-BENCH**：照 `docs/metalio-epd-bench.md` 在真機量各刷新模式，結果交給 EPD-1 調門檻。
- **真機驗收**：每次合併後的 OTA、讀記錄、截圖、耗電數字。

## 還沒定、要 owner 決定的（不要先做）

- 4G 時怎麼連回主機（SPEC §9）：ESP32 跑不了 Tailscale，要嘛開對外入口，要嘛只在家用。
- 背景 App（例如待辦提醒震動）。
- 這台當 BorrowLink Host、把 4G 借給別的節點。
- SD 卡當 USB 隨身碟。
