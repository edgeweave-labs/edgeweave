# BorrowLink Stream binding（提案稿，給 draft-3）

狀態：EdgeWeave P1 的實作寫法，還沒有回寫 BorrowLink。實作在 `link/session.py`，
測試在 `tests/test_link_session.py`。線格式的其他部分（frame、HELLO、ACCEPT、Message 指令）
完全照 `deps/borrowlink/docs/PROTOCOL.md`，這裡只寫「放在 TCP 上」多出來的東西。

## 1. 為什麼

GATT 是 BorrowLink 的原生承載，但 Wi-Fi 上的裝置、模擬節點和 host 服務節點不需要 BLE。
Stream binding 讓它們用同一套 session 與 Message profile，只換承載。

## 2. 記錄格式

TCP 位元組流上，每個 BorrowLink frame 前面加 3 bytes：

| Offset | Field | Size | 說明 |
|---:|---|---:|---|
| 0 | channel | 1 | 0 Control、1 Reliable、2 Realtime |
| 1 | length | 2 | big-endian，後面 frame 的長度（含 3 bytes frame header） |
| 3 | frame | length | 原樣的 BorrowLink frame（seq、opcode、payload） |

channel 對應 PROTOCOL.md §6 的三個 characteristic，規則同 §7：

- Control：HELLO、ACCEPT、STATUS、RESET。
- Reliable：DATA 家族（0x00–0x03）。
- Realtime：DATA 家族，只在 selected_delivery＝REALTIME 時使用。

frame 送到錯的 channel、未知的 channel 值、或 length 超過本端宣告的 `max_rx_payload + 3`，
一律 RESET（PROTOCOL_ERROR／LIMIT_EXCEEDED），和 GATT 一樣。
length 只有 2 bytes，所以 `max_rx_payload` 實際上限是 65532。

## 3. 連線與 session

- 發起端（節點）連上 TCP 後立刻在 Control 送 HELLO（seq 0）；Host 回 ACCEPT（seq 0）。
  兩個方向的 seq 各自從 0 開始，HELLO／ACCEPT 各佔 seq 0，之後從 1 起算。
- `max_rx_payload` 沒有 ATT_MTU 可依，由各端自己決定（P1 預設 2048）；每個方向使用對方宣告的值。
- TCP 本身可靠且有序，所以只支援 RELIABLE。HELLO 要求 REALTIME 時 Host 降級成 RELIABLE（§8 允許）。
- P1 的 Host 只接受 profile＝Message；其他 profile 回 `RESET: UNSUPPORTED_PROFILE`。
- 結束：任一方送 DATA_END_STREAM（`close()`），或 TCP 被關閉；RESET 立即結束雙方。
- 這條承載沒有 bonding，所以「身分」由下一節的 token 取代，並且只聽 127.0.0.1。

## 4. 驗證（P1）

BLE 的 bonding 在這裡不存在，P1 用預先配好的 token：

- Hub 啟動時產生（或讀設定的）token；節點啟動時拿到同一個。
- **session 建立後節點的第一則 Message 必須是 PUBLISH 到 topic 0x0001（能力宣告）**，
  payload 的 `auth` 欄位帶 token（見 `contract/capabilities.toml` 的 `Manifest`）。
- Hub 在收到並驗證這則宣告之前，對其他任何指令都 `RESET: SECURITY_ERROR`。
  token 不符或宣告不合契約也是 `RESET: SECURITY_ERROR`／`REJECTED`。
- 這個做法只在「Hub 只聽 127.0.0.1、同機行程」的 P1 成立；Wi-Fi 上的真節點（P3）不能共用一個明文 token。
  P3 的做法：區網監聽的 port 只收 HMAC 挑戰—回應認證（每個節點一把金鑰、雙向驗證、通過前不處理任何訊息），
  見 `docs/auth.md`（也是給 draft-3 的提案）。TLS 這一階段不做：區網內的竊聽、已建立連線上的插入／竄改擋不住。

## 5. 保留 topic 與 Hub 的行為

EdgeWeave 在 Message profile 之上用的 topic 見 `contract/capabilities.toml`：
0x0001 宣告、0x0002 RPC 請求、0x0003 RPC 回覆、0x0004 目錄、0x0100 起為各節點自己分配的數據點。

- 節點 PUBLISH 0x0001／0x0002／0x0003 給 Hub；Hub 不是轉發給訂閱者，而是自己處理。
- Hub 把 RPC 請求以 DELIVER 送給目標節點（`source_node_id` 填驗證過的呼叫端 id，**沒有對應的 SUBSCRIBE**），
  回覆同理送回呼叫端。這是目前最需要 BorrowLink 正式定義的地方（見下節第 2 點）。
- 目錄在 0x0004，queue policy 是 LATEST：新訂閱者一訂閱就收到完整目錄。

## 6. 對 BorrowLink 協定的疑問與建議（draft-3 候選）

1. **HELLO 沒有 flags 欄位**：KEEP_CONNECTED 只存在於 Beacon；沒有 Beacon 的承載（Stream binding、
   Host 發起的 session）無法表達「session 結束後要不要保持連線」。
2. **沒有「直接送給某個節點」的訊息**：v1 訂閱只有精確 `source_node_id＋topic`、沒有 wildcard，
   所以 Host 要把「別人呼叫我」的請求送給節點時，節點事先不知道對方是誰，無法 SUBSCRIBE。
   我們用「Host 對保留 topic 直接 DELIVER」繞過，建議協定保留一段 topic 當作「點對點，不需訂閱」。
3. **PUBLISH 的 ACK 用哪個 id**：ACK 只有 `request_id`，PUBLISH 只有 `message_id`。
   我們約定 PUBLISH 的 ACK 的 `request_id` 填 `message_id`；DELIVER 也由收端用 `message_id` 回 ACK。文件沒寫。
4. **DELIVER 的 `message_id` 是誰的**：文件只說 publisher 每個 topic 遞增。Host 轉送時是沿用 publisher 的，
   還是 Host 重新編號？我們沿用。
5. **seq 不連續時 RESET 用哪個原因**：文件只說「立即 RESET」，我們用 PROTOCOL_ERROR。
6. **PROTOCOL.md §15.1 說要 Message golden vectors，文件裡實際只有 Beacon 一個**；
   HELLO／ACCEPT／frame 的向量只在 `tests/host/test_wire.c`，Message 指令沒有向量。
7. **session 結束後 LATEST／FIFO 信箱與 lease 的關係**：lease_seconds 非零時「最多保留該秒數」，
   但沒說 Host 重啟、或同一節點用新 session 重連時 subscription 是否保留（subscriber 重連要重新註冊，
   那 lease 的意義只剩信箱內容的保存期限？）。
8. **Presence beacon 的 flags 規則不一致**：§4 說接收端忽略保留位，但 `wire.c` 對 Presence 只要有已知旗標
   就 MALFORMED，對其他 profile 卻放行未知旗標；文件沒有說 Presence 為何特別嚴格。
9. **stream binding 需要認證層**（P3 實作，細節與提案寫在 `docs/auth.md` 最後一節）：GATT 有 bonding，TCP 沒有。
   EdgeWeave 目前在 Message profile 的保留 topic 0x0005 上做互相驗證的 HMAC-SHA256 挑戰—回應（每個 session 兩邊各出新 nonce，
   重放無效）。建議 draft-3 為 stream binding 定義選用的 session 前置握手與失敗時的 RESET 原因，並把「認證之後的逐訊息保護」
   （TLS 或 frame MAC）列為另一個選用層。
