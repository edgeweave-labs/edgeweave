# P3：電子紙的節點韌體（第一塊真板）

目標：`apps/ai-quota` **不改一行**，顯示在真的 Waveshare ESP32-S3 ePaper 1.54G 上；兩次更新之間深度睡眠。owner 2026-11-15 定案：這是用 EdgeWeave 全新做的專案，那台刷節點韌體當專用顯示器，不動現有產品（`~/Projects/esp32-s3-epaper-1.54`）的任何檔案。

分兩段。**A 段不需要硬體，現在就做；B 段要 owner 把板子接上 USB 並提供 Wi-Fi，才能做。** A 段做完就停下來回報，不要自己進 B 段。

## 設計

節點韌體分兩層，中間的介面要小：

- **節點核心**（`firmware/node_core/`，可攜 C，不含任何 ESP-IDF／FreeRTOS／socket 標頭）：BorrowLink session＋Message（用 `~/Projects/edgeweave-borrowlink` 分支 `feat/session-message` 的 core 與 `adapters/common/bl_driver`，銜接方式見那邊的 `docs/adapter-guide.md`）、CBOR、能力宣告、RPC 分派、`display.scene`（直接用本 repo `scene/` 的 validate／render，同一份原始碼）、`node.sleep`、睡眠決策。所有平台相關的事經由一張函式表（送位元組、現在時間、亂數、把 framebuffer 交給面板、讀感測、存取小量持久資料、睡到某時）。
- **平台層**：
  - `firmware/host/`：Linux 版（POSIX socket、framebuffer 存在記憶體）。它就是「用 C 寫的模擬節點」，A 段的驗收靠它。
  - `firmware/idf/epd154g/`：ESP-IDF v5.5.2 專案（target esp32s3），Wi-Fi、lwIP socket、面板驅動、深度睡眠、NVS。面板與板子的驅動**從 `~/Projects/esp32-s3-epaper-1.54/components/board_epd154g` 複製需要的部分過來並註明來源 commit**（不要用路徑引用那個 repo、不要改它）。只拿：面板（`epaper_port`、`board_display`）、電源、I2C／SHTC3、按鈕、電池。語音、OTA、remote log 等產品功能不拿。

BorrowLink 的引用方式：把 `deps/borrowlink` submodule 指到本機的 `~/Projects/edgeweave-borrowlink` 分支（或等效做法），讓版本固定、可重現；在回報裡說明你怎麼固定的。那個 repo 你可以唯讀；發現它有 bug 就回報，不要自己改。

### 會睡覺的節點怎麼運作（通用機制，要進契約）

模擬版的 app 是自己計時去問用量；真機要省電，流程反過來由節點醒來驅動：

1. 節點醒來（計時器或按鈕）→ 連 Wi-Fi → 連 Hub → 發能力宣告（新的 boot id）→ 在 `node.sleep` 發布一個「醒了」的數據點（帶原因：計時、按鈕、首次開機）。
2. 訂閱這個數據點的 app 收到後，決定要送新畫面（`show` 帶 `next_wake_seconds`）還是只回「內容沒變，下次什麼時候再來」（`node.sleep.hint`）。
3. 節點收到其中一個，回覆後就睡。等了一段時間（預設 20 秒，可設定）什麼都沒收到，就照上次的間隔自己去睡，並把「沒人理我」記下來，下次醒來回報。
4. 連不上 Wi-Fi 或 Hub：指數退避的間隔睡回去，畫面保留上一張；連續失敗超過門檻才在畫面角落畫一個離線標記（需要一次刷新，所以不要每次都畫）。

要做的事：
- 契約 `node.sleep` 加「醒了」數據點；模擬節點（Python）也要會發，讓 app 在模擬與真機是同一條路。
- `apps/ai-quota` 改成：螢幕有 `node.sleep` 而且會深睡時，由「醒了」事件驅動；沒有的螢幕維持原本的計時。這是 app 層的修改，允許做，但「同一份 app 同時支援兩種螢幕」而且**不出現任何板子名稱**。原有的 ai-quota 測試全部維持通過。
- Hub 不新增信箱。

### 連線與安全

真板子在區網，不是 127.0.0.1：
- Hub 增加「區網監聽」選項（預設關）：指定要聽的位址，不可預設聽在所有介面。
- 節點認證不能再用明文 token：每個節點一把預先配好的金鑰，連線時做挑戰—回應（HMAC-SHA256），Hub 與節點互相驗證，通過前不處理任何訊息。寫成 `docs/` 裡的一份說明，並列入給 BorrowLink draft-3 的提案（stream binding 的認證）。TLS 這一階段不做，在文件裡寫明目前擋得住什麼、擋不住什麼（區網內的竊聽擋不住）。
- 金鑰、Wi-Fi 名稱與密碼**不進 repo、不進 log、不進 commit**：建置時從 `~/.config/edgeweave/edgeweave.env`（權限 0600）讀，檔案不存在就明確報錯並說明要放哪些欄位。提供 `.example`。

### 分區與救援

- 分區表：`nvs`、`phy_init`、`otadata`、`factory`、`ota_0`、`ota_1`（8MB flash）。節點韌體先放 factory。OTA 更新已接上（Molt 2026-11-17：Hub-push 分塊＋裝置端 `ota::Session` 寫入，真機驗證 v0.0.1→v0.1.1；版號只認 GitHub release）。
- 節點韌體要有「安全模式」：開機時按住 BOOT 鍵就不睡覺、不跑一般流程，只開序列埠等待，確保任何時候都能重新燒錄。
- 免按鍵已驗證（owner 2026-11-16 同日驗證不需另做 USB 更新協議）：`bin/weave device` 會等板子醒來出現序列埠、用 esptool 標準 RTS/DTR 自動 reset 進下載模式、燒完 hard reset 自己重開機——全程不用碰板子，BOOT＋RESET 只留給變磚救援。驗證紀錄：第一次燒完 hard reset 不斷電直接開機（之前以為會斷電是誤判）；自動進下載在真機連續成功（備份時一次、sync 測試一次）。

## A 段：不需要硬體（現在做）

1. 節點核心＋Linux 平台層。驗收：用它取代 Python 的電子紙模擬節點跑 `ai-quota`，**讀回的畫面像素雜湊和 Python 模擬節點的完全相同**（同一份 fixture）；跑 `comfort` 也一樣。加進 `make test`。
2. 「醒了」機制：Python 模擬節點與 C 節點都支援；用虛擬時鐘測「醒來→收到畫面→睡 900 秒」「醒來→內容沒變→只收到 hint」「沒人理→自己睡回去」「連不上→退避」。
3. 區網監聽與 HMAC 認證：測試涵蓋金鑰錯、重放舊的回應、未認證就送訊息。
4. ESP-IDF 專案能編過：安裝 ESP-IDF v5.5.2（含 esp32s3 的 xtensa 工具鏈）到 `~/Projects/.tools/esp-idf-v5.5.2`（和電子紙專案的 `scripts/bootstrap-idf.sh` 用同一個位置與版本；可以直接呼叫那個腳本，它不會改那個 repo）。`idf.py build` 成功，回報 app 大小與剩餘空間。建置用假的 Wi-Fi／金鑰值（從一個測試用的 env 檔），真的值在 B 段才放。
5. `bin/weave` 增加裝置操作的入口（先做不需要硬體就能測的部分）：`weave device build <board>`、`weave device doctor`（IDF 版本、工具鏈、序列埠權限、secrets 檔在不在）。`flash`／`backup` 指令可以先寫好，但 A 段不執行。
6. 寫 `.agents/skills/weave-device/SKILL.md`：照 `DESIGN.md` §5.1 的規則——只經過 `bin/weave`、不直接用 esptool／idf.py flash、驗收要即時的節點 id＋boot id＋讀回的畫面。

A 段不可以做的事：對任何序列埠寫入、燒錄、連接真的裝置。這台主機目前也沒有接任何板子。

## B 段：上真機（等 owner）

需要 owner：把電子紙用 USB 接到 host；把 Wi-Fi 名稱與密碼放進 secrets 檔。之後的步驟（由 agent 經 `bin/weave` 執行，每一步留證據）：

1. `weave device backup`：先把整顆 flash（8MB）讀出來存檔並算雜湊。這是現有產品韌體的完整備份，**備份驗證過之前不寫入任何東西**。
2. `weave device flash`：寫入節點韌體。
3. 驗收：Hub 的能力池出現這個節點（即時的 node id、boot id）；`ai-quota` 的畫面出現在面板上；`weave shot` 讀回的 framebuffer 雜湊和模擬的一致；量測一輪醒著的時間；睡眠期間序列埠安靜；到時間自己醒來（boot id 改變）；按住 BOOT 開機進安全模式；用備份還原得回原本的產品韌體（這一項做不做由 owner 決定，至少要有寫好、說明清楚的還原指令）。
4. 模擬蓋不到、要在真機上看的：四色面板整頁刷新要多久、殘影、深睡電流（沒有電表就寫明沒量）、Wi-Fi 連線時間。

## 回報

A 段結束時回報：每一項的實際結果與指令輸出；像素雜湊比對；`idf.py build` 的大小；從電子紙專案複製了哪些檔案（來源 commit）；ESP-IDF 裝在哪、佔多少空間；B 段開始前 owner 要準備的東西清單；沒做到或不確定的地方。模擬與主機上的結果不可以說成真機結果。
