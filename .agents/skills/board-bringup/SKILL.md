---
name: board-bringup
description: 把一塊實體板子（新板子、新版次，或「驅動說成功、硬體沒反應」的板子）接進 EdgeWeave 時使用：確認版次、決定資料來源、上電與量測、用對照組判斷是軟體還是硬體，以及把結論登記到 boards/*.toml。內容來自 2026-11-19 Waveshare 3.49 觸控條黑屏一整天的教訓。
---

# 板子 bring-up：先確認事實，再寫程式

這份技能講方法，不放腳位。腳位只登記在 `boards/<id>.toml`，每一筆都要寫出處；每塊板子實測得到的操作事實放在本資料夾的 `boards/<id>.md`。
燒錄與備份照 [`weave-device`](../weave-device/SKILL.md) 做。

## 為什麼有這份技能

2026-11-19，3.49 觸控條在面板上一個像素都沒顯示，卡了一整天。事後拆開是四個錯誤疊在一起，每個都會把其他錯誤藏起來：

| 錯誤 | 看起來像什麼 | 真正的原因 |
| --- | --- | --- |
| 用了別的版次的腳位 | 「照原理圖寫的，有出處」 | Waveshare wiki 上沒標版次的原理圖是 V1 的；板子是 V2，重置和背光的腳不同 |
| 照第三方 fork 推出背光極性 | 「範例寫 `0xff - x`，所以低電位有效」 | 那段程式碼在官方包裡根本沒被呼叫，owner 的 repo 早就撤回這個說法 |
| 面板沒有電 | 「所有韌體都只有背光」，連官方韌體也一樣 | 只插 USB 時面板不供電，要長按 PWR；當時所有對照組都在沒電的狀態下測，全部無效 |
| 從 log 推論硬體狀態 | `send init commands success`、`present ok` | QSPI 寫入沒有回應，驅動回報成功只代表位元組送出去了，不代表面板收到 |

另外兩個被證明無效的推論：讀回面板暫存器得到全 0xFF，當成「晶片沒回應」，其實讀取方式本身沒驗證過；認為「framebuffer 讀得回來就代表面板有畫面」，其實 `weave shot` 讀的是節點記憶體，不是面板。

## 鐵則

1. **先確認版次再找資料。** 絲印、SKU、出貨韌體的 app 描述（`esptool image_info` 或開機 log 的 `Project name`／`Compile time`）。同一個型號的不同版次可以換掉好幾支腳（3.49 的 V1→V2 就對調了 RST/TE 和 BL/EXIO_INT）。
2. **資料來源有優先序，不能混用版次：**
   1. 該版次的官方資料：官方 repo 裡對應版次的範例和出貨韌體（例如 `…-V2` repo 的 `11_FactoryProgram/main/user_config.h`、`main.cpp`），以及有標版次的原理圖與 wiki。
   2. owner 在這塊實體板上實測過的 repo（GitHub `edgeweave-labs/*`、`edgeweave-labs/*`，或 Mac 上 `~/Projects/esp32/*` 的本機版本，本機可能比 GitHub 新）。用來交叉核對，裡面的撤回紀錄一定要遵守。
   3. `~/Projects/esp32-bench/bench/boards.py` 核對過的資料。
   4. 第三方 fork、部落格、AI 摘要：只能當線索，不能當出處。
   沒標版次的資料等於沒有出處。
3. **出處寫到檔案與版次。** `boards/<id>.toml` 每一段註解寫 `[V2] repo@commit 檔名：符號`。撤回的說法不要刪掉：劃掉後寫原因，免得下一個人重新推導一次。
4. **上電是第一個要確認的前提。** 帶電池、PWR 鍵或電源鎖存（SYS_EN 一類）的板子，「插著 USB」不代表每一路電都有。對照組要在確定有電的狀態下才算數。
5. **驅動說成功不算證據。** SPI/QSPI 寫入沒有回應；`ESP_OK`、`send init commands success` 都只代表送出去了。像素有沒有上面板，只有三種證據：人眼看、能驗證的讀回（讀取方式本身要先驗證）、量測。
6. **每次真機實驗都要有對照組。** 換自己的韌體之前，先證明同一塊板子在同樣的上電條件下，官方或已知能動的韌體會動。對照組不動，就先查硬體和上電，不要改程式。
7. **讓人眼一眼能判斷。** 要請 owner 看畫面時，畫一張不會跟正常畫面搞混的圖（全螢幕四段純色），並告訴他要看多久、看到什麼代表什麼。
8. **板子是 owner 的。** 按鍵、拔插、斷電都請 owner 做；能用軟體重開就不請他動手。

## 流程

### 1. 識別（只讀）
- `bin/weave device ports`：MAC 前綴、序列埠。
- 讀出貨韌體的 app 描述：專案名、IDF 版本、編譯時間。用來判斷版次，也用來找 owner 自己的原始碼。
- 先做完整備份（`weave device backup … --execute`，讀兩次比對），備份之前不寫入任何東西。

### 2. 收集事實
- 照鐵則 2 的順序打開實際的檔案，不要看摘要。把版次、腳位、開機順序、時序、要不要驅動的線（例如擴充器的輸出遮罩）逐條抄進 `boards/<id>.toml`，並附出處。
- 和 owner 的 repo 逐條對照。不一致的地方先查清楚是誰錯，不要折衷。
- 在本資料夾建 `boards/<id>.md`，記錄上電方式、按鍵行為、已知的坑。

### 3. 建立對照組（換韌體之前）
- 在確定有電的狀態下，燒官方或 owner 能動的韌體，請 owner 確認畫面和輸入正常。
- 目前 `weave device` 只能寫整份備份或自己的映像。要燒官方 bin 又想保留 NVS（例如 BLE bond）時，只能直接用 esptool 寫 NVS 以外的區段（3.49 的寫法見 `boards/waveshare-esp32-s3-touch-lcd-3.49.md`）。這是 `weave-device` 鐵則 1 唯一的例外，要寫進回報，之後應該做成 `weave device` 的功能。

### 4. 移植
- 照官方的順序移植：上電、擴充器、重置時序、初始化指令、送畫面的方式（整幀還是局部、條帶大小、位元組順序）。不要「改良」時序。
- 開機先畫一張純色測試圖，再交給正常流程。送畫面加上計數 log（前幾幀每幀印、之後限頻）。
- 用原始碼守衛測試把查證過的事實釘住，舊的錯誤行為要能讓測試失敗。

### 5. 真機驗證（由淺到深）
1. 開機 log 和預期的順序一致。
2. 測試圖出現（人眼看）。
3. 正式畫面出現（人眼看）。
4. 節點 id、boot id、`weave shot` 讀回的畫面和模擬一致。
5. 閒置關螢幕、喚醒、深睡和電池行為。

哪一層沒驗到就照實寫，不要往上跳。

## 讀序列埠

- 不要用 `cat`。用 termios 115200，或 pyserial 並設 `dtr=False, rts=False`。開序列埠時拉動 DTR/RTS 會讓 USB-Serial-JTAG 重開板子，還可能停在 ROM 下載模式（log 只剩 `waiting for download`）。
- 開機 log 只有在有人讀的時候才收得到：USB 主機沒在讀時，ESP 端的輸出會被丟掉。要抓開機過程，先用 `esptool --before default_reset --after hard_reset chip_id` 重開，0.3 秒內再開始讀。
- USB 重新列舉後埠號可能換（ttyACM0 和 ttyACM1），用 glob 找。
- 讀到的 log 是當時的狀態，不是現在的；先看時間戳和 uptime 再下結論。

## 症狀對照（先查最便宜的）

| 症狀 | 先查 |
| --- | --- |
| 所有韌體（含官方）都只有背光 | 上電：PWR 鍵、電池、鎖存；不要動程式 |
| 官方韌體能顯示、我們的不行 | 逐行比對官方的開機順序、重置時序、擴充器遮罩、送畫面方式、驅動版本 |
| 開機瞬間有雜訊或閃一下，然後全黑 | 面板有電、有被重置；之後送出的像素可能全是同一個值（色表、旋轉、索引） |
| 測試圖出現，正式畫面是黑的 | 正式畫面的內容或時機（節點在連上 Hub 前畫的畫面、深睡關螢幕），不是面板 |
| 顏色怪、邊緣有雜訊 | RGB565 位元組順序（QSPI 面板要高位元組在前） |
| 觸控 I2C 在每個階段都 NACK | 先用官方韌體確認觸控本身會動，不會動就是硬體或上電問題 |
| 重開後一直是 `waiting for download` | GPIO0 被拉低（BOOT 鍵、外殼壓到），或開序列埠時拉動了 DTR/RTS |

## 已建檔的板子

| 板子 | 實測資料 |
| --- | --- |
| Waveshare ESP32-S3-Touch-LCD-3.49 V2 | [`boards/waveshare-esp32-s3-touch-lcd-3.49.md`](boards/waveshare-esp32-s3-touch-lcd-3.49.md) |
| Seeed reTerminal E1002 V1.2 | [`boards/seeed-reterminal-e1002.md`](boards/seeed-reterminal-e1002.md) |
| Metalio E-Ink 4 | [`boards/metalio-e-ink4.md`](boards/metalio-e-ink4.md) |
