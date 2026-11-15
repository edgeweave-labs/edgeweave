# 給在這個 repo 工作的 agent

先讀 `DESIGN.md`，再讀目前階段的 `SPEC-P*.md`。所有說明和回報用繁體中文。

## 規則

- **一件事一個主人**
  - 線格式（frame、session、profile 的位元組）只在 `deps/borrowlink` 的上游 repo 改，這裡不另寫第二份定義。Python 端的實作要用 BorrowLink `docs/PROTOCOL.md` 的 golden vector 測。
  - 能力的種類、方法、數據點、topic 只在 `contract/capabilities.toml` 定義。其他地方要用就從產生的檔案讀，不抄數字。
  - 板子資料只在 `boards/*.toml`，每一筆要寫來源；腳位沿用 `~/Projects/esp32-bench/bench/boards.py` 核對過的資料，不猜。
- **場景驗不過就整份拒絕**，不裁切、不夾限。每加一種元素，驗證規則和渲染要一起加。
- **渲染器和 validator 是純函式**，沒有全域狀態，裝置和模擬器編同一份 C。
- app 不直接碰某一塊板子，只用 `weave.need()` 拿到的能力。
- 修正要通用，不寫死某個裝置 id 或某個 app 的特例。

## 環境

- Python 用 `/usr/bin/python3`（3.14，有 Pillow）。只用標準函式庫加 Pillow；測試用 `-m unittest`，這台沒有 pytest。
- C 用 `gcc`＋`make`。Lua 5.4 原始碼放 `deps/lua`（vendored）。
- 暫存檔放 `/var/tmp`，不要放 `/tmp`（有容量上限）；測試建立的暫存要自己清掉。
- commit 身分 `edgeweave-labs <319481507+edgeweave-labs@users.noreply.github.com>`，訊息不加 Claude 署名。不要 push。

## 做完的定義

- `make test` 全過，而且新測試在沒有這次修改時會失敗。
- 動到畫面的修改要附 `bin/weave demo` 產生的 PNG，自己先看過。
- 沒做到或不確定的事直接寫出來，不要用模擬的結果冒充真機結果。
