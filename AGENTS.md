# 給在這個 repo 工作的 agent

先讀 `DESIGN.md`，再讀目前階段的 `SPEC-P*.md`。所有說明和回報用繁體中文。

## 規則

- **一件事一個主人**
  - 線格式（frame、session、profile 的位元組）只在 `deps/borrowlink` 的上游 repo 改，這裡不另寫第二份定義。Python 端的實作要用 BorrowLink `docs/PROTOCOL.md` 的 golden vector 測。
  - 韌體分層與兩個外部函式庫（Molt、BorrowLink）的規矩：見 `DESIGN.md` 的「韌體分層與外部函式庫的規矩」（4.6）。通用的部分進對應的函式庫（在它們自己的 repo 改、附它們的測試），edgeweave 專屬的語意留在 edgeweave；板子層不碰 OTA。
  - 能力的種類、方法、數據點、topic 只在 `contract/capabilities.toml` 定義。其他地方要用就從產生的檔案讀，不抄數字。
  - 板子資料只在 `boards/*.toml`，每一筆要寫來源（檔案＋版次）。動腳位或 bring-up 前先讀 `.agents/skills/board-bringup/SKILL.md`：先確認板子版次，再照「該版次的官方資料 → owner 實測過的 repo（edgeweave-labs/*）→ esp32-bench 核對過的資料」的順序取資料，不混用版次、不從第三方 fork 推論、不猜。驅動回報成功不算硬體有動；先用官方韌體在確定有電的狀態下做對照組。
- **場景驗不過就整份拒絕**，不裁切、不夾限。每加一種元素，驗證規則和渲染要一起加。
- **渲染器和 validator 是純函式**，沒有全域狀態，裝置和模擬器編同一份 C。
- app 不直接碰某一塊板子，只用 `weave.need()` 拿到的能力。
- 修正要通用，不寫死某個裝置 id 或某個 app 的特例。
- **本體只放通用的東西**：別人拿到 EdgeWeave 也會想要的才放這裡；只有某個人、某個家才有意義的能力、提供者、板子，做成外掛放在別的 repo（`docs/plugins.md`），本體不引用它；外掛不帶 app。
  `make check-clean`（也在 `make test` 裡）擋私人字眼、私人位址、個人信箱、`examples/` 裡不是範例的 app，沒有白名單；要例外就改寫成通用說法。
- **app 的位置**：`examples/` 只放刻意維護的範例（`app.toml` 要有 `example = true`）；使用者做的 app 放工作區（設定檔 `edgeweave.toml` 的 `workspace`，用 `weave config` 看，預設 `~/.local/share/edgeweave/apps/`；程式裡不准寫死別的路徑）。
  工作區是普通資料夾，裡面每個 app 是自己的 git repo（`app.toml` 在 repo 根目錄）；`weave app new` 建資料夾、`git init`、第一個 commit，vibe 每一輪在該 app 的 repo commit，測試放 app 自己的 `tests/`、用 `weave app test <app>` 跑。這些都不寫進這個 repo。

## 工作台的 vibe 模式

工作台裡「說一句話做出功能」叫起來的 agent 照 `.agents/skills/weave-app/SKILL.md` 的「vibe 模式」一節做事：只能寫工作區裡的 `<名稱>/`（那個 app 自己的 repo，不碰 `.git/`；不是這個 repo）、只能跑 `bin/weave`（`mock`／`shot`／`press`／`set`／`pool`／`doctor`／`vibe`／`icon`）；圖示要從 assets 的真圖用 `weave icon` 轉成 16x16 點陣，不要手畫，自己用 `bin/weave vibe check` 讀回畫面看圖、修到對；平台做不到的用 `bin/weave vibe needs` 說明，不要改平台。

## 做功能的順序（照 Mosaico Vibe 的三個回饋圈）

1. **設計確認**：畫面長什麼樣還沒定時，先用 `weave mock` 出目標尺寸的圖給人看，確認前不寫 app。只是改顏色、間距這種明確要求可以直接做。
2. **模擬驗證**：在模擬節點上跑真的 app，看圖、看 trace，把版面、切字、換頁、計時的問題修完。
3. **真機驗證**：只有模擬蓋不到的（真的輸入、顯示效果、耗電、連線）才優先上真機，並寫明還有哪些沒驗到。

- 所有操作只經過 `bin/weave`。真機階段不直接用 `esptool`、`idf.py flash`，不猜 flash 位址。
- 驗收要有即時證據：節點 id、boot id、從節點讀回的畫面。快取的狀態、「送出成功」、「重連成功」都不算驗收。
- 指令輸出只看摘要；完整 log 在檔案裡，需要時依關鍵字或範圍讀，不要整份讀進來。

## 環境

- Python 用 `/usr/bin/python3`（3.14，有 Pillow）。只用標準函式庫加 Pillow；測試用 `-m unittest`，這台沒有 pytest。
- C 用 `gcc`＋`make`。Lua 5.4 原始碼放 `deps/lua`（vendored）。
- 暫存檔放 `/var/tmp`，不要放 `/tmp`（有容量上限）；測試建立的暫存要自己清掉。
- commit 身分 `edgeweave-labs <319481507+edgeweave-labs@users.noreply.github.com>`，訊息不加 Claude 署名。不要 push。

## 做完的定義

- `make test` 全過，而且新測試在沒有這次修改時會失敗。
- 動到畫面的修改要附 `bin/weave demo` 產生的 PNG，自己先看過。
- 沒做到或不確定的事直接寫出來，不要用模擬的結果冒充真機結果。
