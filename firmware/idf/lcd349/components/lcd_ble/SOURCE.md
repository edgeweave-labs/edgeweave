# 來源

這個目錄的 GATT server 是手寫的（沒有從別的 repo 複製）。依據與腳位：

- GATT layout（service UUID `8767BAC8…`、Control `…B5871EC`、Reliable `…C183F89`、
  一個 value 一幀、channel 由 characteristic 決定）：BorrowLink `PROTOCOL.md` §6-§8。
- NimBLE API（server、indicate、bonding、ATT_MTU）：ESP-IDF v5.5.2 內建
  `components/bt`（`host/nimble`＋`porting/nimble`），沒有加 managed component。
- 腳位：QSPI／I2C 沿用 lcd_board 同一份（`board_display.hpp` 的 V2 pinout），
  這裡不碰 GPIO，只用 NimBLE 的軟體介面。
- 加密：characteristic 要求 min_key_size 16＋NimBLE bonding（No IO JustWorks，
  NVS 存 bond）；未加密的寫直接拒收，BlueZ 會自己加密重試。
- MTU：ATT 上限 527（`BLE_ATT_MTU_MAX`），預設要 512（`BT_NIMBLE_ATT_PREFERRED_MTU`）；
  實際值看連線協商，session 宣告 `max_rx = ATT_MTU - 6`。
- Indicate 一次只能飛一個（NimBLE 的限制）：裡面排隊，確認回來（`NOTIFY_TX`）
  才送下一個；大場景會被切成小幀慢慢送，慢但不會壞。

刻意的取捨（v1）：
- 只做 Control＋Reliable Data；Realtime characteristic 先不開。
- 一個連線一個 session；斷線就整個重來（和 Wi-Fi 斷線一樣走深睡重開）。
- Wi-Fi 完全不開的條件是開機時 central 已經在（`ble_wait_link` 8 秒）；
  沒等到就走 Wi-Fi（`ble_shutdown` 關廣播）。
- 觸控中斷腳沒有接到 ESP（見 `lcd_board/SOURCE.md`），深睡只能靠計時器和 BOOT 鍵喚醒；
  有線待命時照樣 250ms 輪詢觸控。
