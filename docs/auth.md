# 區網節點的認證（HMAC 挑戰—回應）

狀態：EdgeWeave P3 的實作（`hub/auth.py`、`firmware/node_core/node_core.c` 的 `do_auth`、`hub/client.py`）。
**也是給 BorrowLink draft-3 的提案**：stream binding 的認證，見最後一節。測試：`tests/test_auth.py`。

## 為什麼

P1 的 stream binding 只聽 127.0.0.1，用一個共用的 token（`docs/stream-binding.md` §4）。真板子在區網上，
token 以明文在網路上走、所有節點共用一把，不夠。所以：

- 每個節點一把**預先配好的金鑰**（32 bytes 隨機，`openssl rand -hex 32`）。
- 連線時 Hub 與節點做挑戰—回應（HMAC-SHA256），**互相驗證**。
- 通過之前 Hub **不處理任何訊息**。

## 區網監聽（預設關）

`bin/weave hub --listen-lan 192.0.2.20:7788`（金鑰從 `~/.config/edgeweave/edgeweave.env` 讀；`--secrets` 可換檔）。

- 127.0.0.1 上原本的 token 監聽照舊，給本機的工具與 app 用；區網監聽是**另一個 port**，只收 HMAC 認證的節點。
- 位址一定要寫具體的區網位址；`0.0.0.0`、`::`、空字串一律拒絕（不可預設、也不可輕易聽在所有介面）。
- 沒有任何節點金鑰就不開（不能只靠明文 token 對外）。
- 程式裡：`Hub(token, keys={節點名稱: 金鑰}, lan_listen=(位址, port))`。

## 握手

session（BorrowLink HELLO／ACCEPT）建立之後、能力宣告之前，走保留 topic `auth`（0x0005，`contract/capabilities.toml`）。
`Nn`、`Nh` 是節點與 Hub 各自產生的 16 bytes 隨機數，`K` 是這個節點的金鑰，`id_n`、`id_h` 是兩邊 HELLO／ACCEPT 裡的 node_id（8 bytes big-endian）：

```
節點 → Hub   PUBLISH auth  AuthHello    { nonce: Nn }
Hub  → 節點  ACK
Hub  → 節點  DELIVER auth  AuthChallenge { nonce: Nh, proof: P_hub }
節點 → Hub   ACK（對那則 DELIVER）
             節點驗證 P_hub；不對就 RESET: SECURITY_ERROR，不送自己的證明
節點 → Hub   PUBLISH auth  AuthResponse  { proof: P_node }
Hub  → 節點  ACK（Hub 驗證通過；不通過就 RESET: SECURITY_ERROR）
節點 → Hub   PUBLISH manifest …（之後和 token 模式一樣；宣告裡的 auth 欄位送空字串）
```

```
P_hub  = HMAC-SHA256(K, "edgeweave-auth-v1:hub"  ‖ id_n ‖ id_h ‖ Nn ‖ Nh)
P_node = HMAC-SHA256(K, "edgeweave-auth-v1:node" ‖ id_n ‖ id_h ‖ Nn ‖ Nh)
```

- 兩個方向用不同的 label，所以一方的證明不能被拿去當另一方的（防反射）。
- node_id 綁進去，所以金鑰屬於哪個節點是固定的：Hub 用 HELLO 的 node_id 找金鑰，宣告裡的名稱也必須是那把金鑰的主人（名稱與 node_id 的對應：`hub/ids.py`）。
- 每個 session 兩邊各出一個新的隨機數，所以**重放舊的回應沒有用**：Hub 這次給的 `Nh` 和錄下來的那次不同，`P_node` 對不上。
- 比對一律固定時間（`hmac.compare_digest`／`node_ct_equal`）。
- 通過之前，任何不是 AuthHello 的第一則訊息（宣告、訂閱、RPC…）都直接 `RESET: SECURITY_ERROR`，Hub 不處理、不進 trace 的 manifest／subscribe／rpc。
- 時限：握手每一步最多 `first_message_timeout`（預設 5 秒）。

## 金鑰放哪

`~/.config/edgeweave/edgeweave.env`（權限 0600；太寬會被拒絕）。欄位與範例：`config/edgeweave.env.example`。
Hub 用 `EDGEWEAVE_NODE_NAME`＋`EDGEWEAVE_NODE_KEY`（和 `EDGEWEAVE_NODE_KEYS=名稱:金鑰,…` 其他節點）；節點韌體建置時（`bin/weave device build`）把自己那一把編進映像。

- **金鑰、Wi-Fi 名稱與密碼不進 repo、不進 log、不進 commit。** trace 與 log 裡沒有金鑰（有測試）。
- 金鑰在節點的韌體映像裡（flash 中是明文）：韌體映像（`build/fw/idf-*/`）和 flash 備份都當機密。
  目前沒有開 flash 加密與 secure boot；拿到板子實體的人讀得出金鑰。這一階段不處理。

## 目前擋得住什麼、擋不住什麼

擋得住：
- 區網上沒有金鑰的人**連不進來**：不能宣告成節點、不能訂閱、不能呼叫 RPC。
- 不知道金鑰的假 Hub 騙不了節點（節點先驗 Hub 的證明）。
- 錄下別人的握手再重放。
- 一個節點的金鑰被拿走，只影響那一個節點（每個節點一把）；換金鑰就是重新建置那個節點。

**擋不住：**
- **區網內的竊聽**：握手之後的訊息（場景、感測值、RPC）是明文，沒有加密。TLS 這一階段不做。
- **已建立連線上的插入與竄改**：握手只在連線一開始證明雙方身分；之後沒有逐訊息的 MAC，能對這條 TCP 連線注入封包的人（同一個區網的中間人）可以插入或改訊息。
- 取得節點實體或 flash 備份的人讀得出金鑰（見上）。
- 阻斷服務（區網內有人一直連、一直失敗；Hub 有握手時限，但沒有速率限制）。

要補上前兩項，需要 TLS（或逐訊息 MAC）；那是 stream binding 承載層的事，見下一節。

## 給 BorrowLink draft-3 的提案：stream binding 的認證

（對應 `deps/borrowlink/docs/draft-3-proposal.md` §1.2「沒有 bonding。身分驗證由承載層之上負責」。這份是 EdgeWeave 目前的做法，供 BorrowLink 決定要不要收進協定。）

1. **stream binding 需要自己的認證層。** GATT 有 bonding；TCP 沒有。建議在 draft-3 為 stream binding 定一個選用的 session 前置握手，
   不要讓每個應用層各自發明。
2. 建議的形式：HELLO／ACCEPT 之後、Message profile 的指令之前，雙方交換一次 nonce 並互相證明持有預先共享的金鑰
   （HMAC-SHA256、兩個方向不同 label、綁定雙方 node_id 與兩個 nonce）。通過前，接收端對其他任何 frame 一律 `RESET: SECURITY_ERROR`。
3. 這需要 BorrowLink 定義的東西：握手的訊息怎麼承載（EdgeWeave 目前用 Message profile 的保留 topic 0x0005，
   見 draft-3 §2.1 的保留區段；若放在協定層，可能是 HELLO 之後的兩個新 opcode）、nonce 與 proof 的長度（16／32 bytes）、
   失敗時的 RESET 原因（`SECURITY_ERROR`，draft-2 已有）。
4. 重放防護靠兩邊各自的新 nonce，不需要時鐘或計數器（睡覺的節點沒有可靠時鐘）。
5. 建議同時定義「認證通過之後的逐訊息保護」（TLS 或逐 frame MAC）是另一個選用層；認證握手與它彼此獨立。
