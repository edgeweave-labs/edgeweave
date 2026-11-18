# BLE 橋（host 端）：`bin/weave ble-bridge`

host 用內建藍牙當中央，把講 BorrowLink GATT 的節點（目前是規劃中的 ESP32
韌體；P4 的工作）接到 Hub。這座橋只轉框、不跑 session、不碰金鑰：
GATT value 與 Hub stream 幀一對一互換，channel 決定用哪個 characteristic。

## 前置：配對（一次就好）

BorrowLink 要求 bonded＋encrypted link，session 跑起來之前就要配好。
用系統的 bluetoothctl（BlueZ 5.87，`bluetooth` 服務要是 active）：

```
bluetoothctl
scan on            # 等裝置的 BorrowLink 廣播出現（記下位址）
pair AA:BB:CC:DD:EE:FF
trust AA:BB:CC:DD:EE:FF
quit
```

配對資訊存在系統裡（`/var/lib/bluetooth`），之後不用重配。
換了板子（同一個 bond 上出現不同的 node_id）橋會直接拒絕並說明，
不會靜靜把別人的裝置接進來。

## 跑起來

```
bin/weave ble-bridge AA:BB:CC:DD:EE:FF
```

流程：掃描（只收 BorrowLink service 的廣播，30 秒找不到就停）→
確認已配對 → 連線 → 找三個 characteristic（目前只用 Control 與 Reliable Data）
→ 用 AcquireNotify／AcquireWrite 拿 fd → 連 Hub → 兩邊互轉，直到一邊斷線。

結束（Ctrl-C 或任一邊斷線）會關掉 fd；GATT 連線交給 BlueZ 處理。
想常駐就包成 systemd user unit（和 Hub 一樣），斷線要人重跑——自動重連
是產品政策，以後再決定。

## 驗證（還沒有真板子時）

轉框邏輯有單元測試：`python3 -m unittest tests.test_ble_bridge`
（分段到達、雙向 round-trip、HELLO／ACCEPT 的 node_id 解析、MTU 上限、
bond 換 node_id 拒收、位址格式）。

真機驗證清單（等韌體的 GATT adapter 好了之後）：
1. 板子開廣播，`bluetoothctl scan on` 看得到 BorrowLink service。
2. 配對後跑橋，Hub 的能力池出現該節點（和 WiFi 節點一樣的宣告）。
3. `weave usage`／app 讀得到它的數據；MTU 協商後大場景一次 show 就過。
4. 把藍牙關掉再打開：橋報 GATT 斷線並結束（結束碼非 0），重跑接回去。

## 限制（v1，刻意的）

- 只做 RELIABLE（和 stream binding 一樣）；REALTIME 的 characteristic 不訂閱。
- 只接已經配對好的裝置：現場配對流程（agent／確認）還沒做。
- Hub 那一側走既有的 stream binding TCP（預設是本機 Hub）；Hub 本人完全不用改。
- 需要系統套件 dbus-python 與 pygobject（`weave doctor` 會檢查；缺了就明白講怎麼裝）。
- 同時間只服務一台裝置（BorrowLink v1 本來就只允許一條 GATT link 上一個 session）。
