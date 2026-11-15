# P2：把 BorrowLink 的 C 端做到能讓裝置連上 Hub

owner 2026-11-15 定案：AI 用量顯示器要用這套全新的專案做，電子紙那台刷 EdgeWeave 節點韌體，不是在現有產品上加功能。所以 P2 的範圍收斂成「第一塊真板（P3）需要的那一段」，其餘照 BorrowLink PROTOCOL.md §16 的順序留到之後。

工作地點：`~/Projects/edgeweave-borrowlink`（BorrowLink 的獨立 clone，分支 `feat/session-message`）。不要放在 `~/Projects/borrowlink`——電子紙專案的 CMake 會把那個路徑當成本機開發版本拿去用。只做本機 commit，不 push。

## 要成立的事

1. **session 狀態機**（`src/session.c`）：照 PROTOCOL.md §8、§14 的 deterministic reducer 介面 `bl_session_step(state, event, action)`。P2 只需要：發起端（裝置）送 HELLO、收 ACCEPT、RELIABLE、seq 檢查（不連續就 RESET）、DATA family 的收送與邏輯訊息邊界、`KEEP_CONNECTED` 回到 idle、RESET。REALTIME 與 responder 角色可以先回 unsupported，但介面要留好。
2. **Message profile**（`profiles/message.c`）：§11 的五個指令的編解碼，加上訂閱端需要的最小狀態（未 ACK 的 request_id 不重用、message_id 遞增）。streaming：不得要求呼叫者先把整則訊息組好。
3. **Stream binding 的 C 端**：照 `~/Projects/edgeweave/docs/stream-binding.md`（本專案的提案稿）。core 仍然不做 I/O——binding 只是「位元組進來→frame 事件」「frame 動作→位元組出去」的純函式，socket 由 adapter 處理。
4. **Linux 參考 adapter＋小程式** `examples/linux-node/`：用 POSIX socket 連到 EdgeWeave 的 Python Hub，發布一份能力宣告、發布一個數據點、收一個 RPC 並回覆。這是 P3 韌體的雛形，也是互通測試的 C 端。
5. **互通測試**：一個指令同時起 Python Hub（`~/Projects/edgeweave`）和 C 小程式，驗證上面那個流程，trace 裡看得到 C 節點出現在能力池。

## 必須守住的邊界（BorrowLink 自己的規則，§14）

純 C11、不配置 heap、不開 thread、不做 I/O、不讀時鐘與亂數、不含任何 ESP-IDF／FreeRTOS／socket 標頭；state、buffer、time、random、limits 全由呼叫者提供；一次 event 最多一個 action。public header 要同時能被 C11 和 C++17 include。

## 測試

- 沿用 repo 的 `tests/host/run.sh` 做法；parser 和 reducer 要能在 ASan／UBSan 下跑。
- golden vector 取自 PROTOCOL.md；另外和 EdgeWeave 的 Python 實作交叉比對（兩邊編出來的位元組要一樣）。
- §15.1 列的項目中屬於這次範圍的都要有：截斷輸入、保留 opcode、長度錯誤、整數溢位、RELIABLE seq 不連續、合法與非法的狀態轉移、caller 緩衝區邊界、零長度 payload、fake adapter 跑完整的 連線→session→idle。

## 協定文件

發現 PROTOCOL.md 不清楚、或 Python 端與 C 端對同一段文字的理解不同時，**不要自己選一邊默默實作**：列在回報裡，並在 `docs/draft-3-proposal.md` 寫成修訂建議（stream binding、保留 topic 區段、以及你發現的歧義）。協定是 owner 的，改不改由他決定。

## 不在 P2

BLE GATT adapter、bonding、HTTP profile、REALTIME、Opaque stream、ESP-IDF 元件包裝（P3）。
