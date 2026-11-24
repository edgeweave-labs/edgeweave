# SPEC-METALIO：Metalio E-Ink 4 換成 EdgeWeave 自己的系統（裝置上跑 app）

日期：2026-11-23　狀態：設計稿，等 owner 核可

## 0. 為什麼做

owner 2026-11-23：
- 「這台定位我打算當作 PDA 一樣」——看**行程、待辦、記事，還有 主機狀態**。目前不帶出門，但可以考慮。
- 「原本那套雲端台灣根本用不了」→ 不用原廠系統。
- 「直接整套系統架構重改吧，官方的太肥了，應該可以是乾淨的系統＋SD 卡支援 app」。
- 「基本上是 B，請把底打好，一樣要支援 borrow net、molt 等等」。
- 「可以考慮跟手機助理整合，應該是一套閉環」；「iPhone 先能同步行事曆就好」。

B＝精簡底層韌體＋把 EdgeWeave 的 Lua 執行器移植到裝置上，app 放在 SD 卡。這是 DESIGN.md 4.4「同一份 Lua 之後可以放到有餘裕的裝置上跑」、P7「app 放到裝置上跑」的第一次落地；這台（8MB PSRAM＋SD）是第一塊撐得起的板子。

**這份 spec 只管「底」**：板子、韌體、裝置端 runtime、SD app、Molt、BorrowLink（含借網路）、4G。行程／待辦／記事的資料閉環（以 主機為唯一來源、手機助理與 PDA 都是它的端）是下一份 spec（SPEC-PIM），這份只確保底層撐得住它（見 §6）。

## 1. 目標、不做、失敗的樣子

目標
1. 原廠韌體整個換掉；開機到可操作的主畫面，不連雲端、不依賴任何大陸服務。
2. 裝置上跑 Lua app：app 是 `app.toml`＋`main.lua`，**和 Hub 上的 app 同一種寫法、同一份 weave API**；`weave.need()` 先找本機能力，找不到才經 BorrowLink 借 Hub 的。
3. app 從 SD 卡載入；也能由 Hub 推送安裝到 SD（同一個發布單位，DESIGN 4.5 的 app 發布契約）。
4. 斷線照常可用：已裝的 app、上次同步的資料、中文顯示都不需要 主機。
5. 底層照 DESIGN 4.6 分層：Molt 管 OTA／遠端 log／救援；BorrowLink 管連線，**包含借網路（HTTP profile）與 BLE 承載**；node_core 管能力與 RPC；板子層只管硬體。
6. 網路三條路：Wi-Fi（主）、4G（卡槽的台灣 SIM）、借網路（BorrowLink HTTP profile，向手機或 主機借）。

不做（這份）
- 不做原廠的百問 AI、閱讀器、雲端傳輸、USB 鏡頭、藍牙音訊模式、麥克風／喇叭（硬體保留，驅動之後要用再加）。
- 不用 LVGL（ADR-0003）、不在裝置上呼叫 LLM（ADR-0014）、不自己發明語言或 VM（Lua 5.4，vendored）。
- 4G 連 Hub 的對外入口（ESP32 跑不了 Tailscale）這次不做，見 §9。
- 不做手機助理那一側（SPEC-PIM 與 DESIGN P4 的事）。

失敗的樣子（就算功能都「能跑」也算失敗）
- 底層又長回原廠那樣：單體大程式、上層功能寫死在韌體裡。**新功能要能只靠裝一個 app 做到，不用改韌體。**
- 裝置端 app 和 Hub 端 app 寫法分岔（有「只能在裝置上用」的 API）。
- 一個 app 寫壞就讓整台當掉、要重刷韌體。
- 為這塊板子在 node_core／Molt／BorrowLink 裡寫特例。
- OTA 或救援沒在真機演練過就宣稱完成。

## 2. 已查證的硬體事實

**出處代號**
- **[CZ]**：官方開源韌體 `github.com/CloudZao/Metalio-E-INK4` @ `d12f481f4a42420634bb56a928f3959a977367d4`（2026-10-13，v2.0.63，MIT），`main/boards/metalio-e-ink-4/config.h`、`README.md` §7、`partitions/v1/16m.csv`、`main/boards/common/board/uart_eth_modem.cc`。
- **[DEV]**：owner 這台的實機紀錄（2026-11-23）：開機 log `~/Projects/maintainer/out/metalio-e-ink4/factory-boot.log`、4G 切換 log `cell-switch.log`、esptool 讀晶片資訊。
- **對照組**：原廠 flash 整份備份 `~/Projects/maintainer/out/metalio-e-ink4/factory-flash-16MB.bin`（verify_flash 比對過，含 sha256；**內有 owner 的 Wi-Fi 密碼，不進 repo、不外傳**）。原廠是 v2.0.65（IDF v5.5.5），比公開 repo 新；行為以實機為準，[CZ] 原始碼當參考。還原：`write_flash 0` 該檔。

**晶片 [DEV]**：ESP32-S3 (QFN56) rev v0.2，PSRAM 8MB（Octal），flash 16MB，MAC 前綴 `10:20:ba`，USB 是內建 USB-Serial/JTAG（`303a:1001`，/dev/ttyACM0）。原廠跑起來時內部 RAM 只剩約 53KB——新系統把大東西（framebuffer、Lua heap、字型快取）一律放 PSRAM。

| 功能 [CZ] | GPIO | 備註 |
|---|---|---|
| EPD SPI3：MOSI／SCLK／CS／DC／RST／BUSY | 8／14／45／13／18／9 | SSD1677，800×480，10 MHz；有 4 灰階 LUT（`epd_lut_4gray.h`）與局部刷新 |
| I2C：SDA／SCL | 41／42 | TCA9555 0x20、CST816S 0x15、PCF8563 0x51、BQ27220 0x55、CX25601N 0x6B、SC7A20H 0x19 |
| 觸控 INT | 1 | CST816S，原生直向 480×800；RST 在 TCA9555 P1.1（低有效） |
| IO 擴充 INT | 2 | ACCEL_INT 在 TCA9555 P1.4 |
| SDMMC 1-bit：CLK／CMD／D0／DAT3 | 38／40／39／46 | DAT3 必須保持高（46 只能輸入＋上拉） |
| BOOT／POWER 鍵 | 0／3 | POWER 接電源 IC；短按／長按 3 秒硬關機由電源 IC 處理 |
| 震動馬達 | 44 | 高有效，35ms 短震 |
| 4G（NT26）UART TX／RX／MRDY／SRDY | 12／11／21／5 | 見下 |
| 藍牙音訊 UART2 TX／RX | 48／47 | 這次不用 |
| I2S 麥克風 WS／DIN、喇叭 BCLK／DOUT | 43／17、6／7 | 這次不用 |
| USB D-／D+ | 19／20 | 經 FSUSB42UMX；TCA9555 P0.0 高＝燒錄／除錯、低＝鏡頭 |

TCA9555 [CZ]：P0.0 USB_MUX_SEL、P0.1 PA_SWITCH、P0.4 PA、P0.5 SCREEN_SOCKET_PWR、P0.6 MAIN_PWR、P0.7 音量−（低有效）、P1.0 音量＋、P1.1 TOUCH_RST、P1.3 PWR_KEY_PULSE（軟體關機脈衝）、P1.4 ACCEL_INT。原廠開機輸出 `out=0x0a73`［DEV］。

面板虛擬鍵 [CZ]：觸控座標 Y=900（面板外），左鍵（橘色圓鍵）x=80、中鍵 x=400、右鍵 x=240（真機 2026-11-24 確認；座標是觸控晶片的固定值，不是幾何位置）。

**開機必做 [CZ][DEV]**：TCA9555 拉 MAIN_PWR、SCREEN_SOCKET_PWR、**USB_MUX_SEL=高**（否則下次燒不了錄）、TOUCH_RST 低→高、PWR_KEY 維持高、PA 關。

**4G [DEV]**：模組回報 `XJ_EC718PM_Modem_AI801_V0101.001.b05`（利爾達 NT26，移芯 EC718PM）。內建一張大陸流量卡（ICCID 898608…、IMSI 46013…），在台灣**註冊被拒**。機身有實體卡槽；切槽指令 `AT+ECSIMCFG="SimSlot",X` [CZ]（哪個槽號是實體槽，真機確認）。頻段以中國版 NT26 推測為 B1/3/5/8＋TDD 34/38/39/40/41（未在本機查證，用 `AT+ECBAND?` 或同類指令讀回後寫進 toml）。

**電源 [CZ][DEV]**：單顆鋰電＋BQ27220 電量計（原廠 SOC 是電壓線性估算）、CX25601N 充電 500mA；實測滿電 4.36V。

**已知的坑**：關機狀態插 USB 會 `error -71` 列舉失敗，開機後要重插；啟用 SD 當 USB 隨身碟時燒錄口消失（互斥）。

## 3. 做法比較（owner 已選 B）

| | 做法 | 取捨 |
|---|---|---|
| A | 薄節點，app 全在 Hub 跑，SD 只當快取 | 最省事；但不是「SD 卡裝 app」，主機一斷就不能用 |
| **B（選定）** | 精簡底層＋裝置端 Lua runtime，app 在 SD | 和 Hub 同一套 app 寫法；離線可用；EdgeWeave 第一次有裝置端 runtime，之後別的板子也能用 |
| C | SD 上放 C 原生可載入模組 | 最快；但沒有沙箱（一個 app 壞整台掛）、agent 難寫、和 Lua 生態分岔 |

## 4. 架構

```
 SD:/apps/<名稱>/app.toml＋main.lua      flash:sys 分區：內建 app（主畫面、設定）＋備用字型
            │ 載入                                 │
 ┌──────────▼─────────────────────────────────────▼──────────────────────┐
 │ 裝置端 weave-rt（Lua 5.4 沙箱，heap 在 PSRAM）                          │
 │   weave.need() → 本機能力表 ─────┐  找不到 → 經 BorrowLink 向 Hub 借     │
 ├──────────────────────────────────┼─────────────────────────────────────┤
 │ node_core（不變的可攜核心）：宣告、RPC、display.scene、睡眠、認證         │
 │ 本機能力提供者：display.scene、input.touch、input.button、sense.battery、 │
 │   haptic、raster.text（本機字型）、net.http、net.status（新）＋weave.store │
 ├────────────────────────────────────────────────────────────────────────┤
 │ ew_compat → Molt（OTA、救援、遠端 log、reset reason）                     │
 │ BorrowLink：TCP stream binding（有）、BLE GATT＋HTTP profile（補做）       │
 │ 網路：Wi-Fi／4G（esp_netif）／借網路（BorrowLink HTTP）                   │
 ├────────────────────────────────────────────────────────────────────────┤
 │ 板子層 firmware/idf/metalio：腳位、分區、SSD1677、CST816S、TCA9555、       │
 │   BQ27220、CX25601N、PCF8563、NT26、SDMMC、震動                           │
 └────────────────────────────────────────────────────────────────────────┘
```

### 4.1 關鍵決定

1. **一份 runtime，兩個平台**。`runtime/weave_rt.c` 拆成「可攜核心」（Lua 沙箱、weave 模組、CBOR、事件迴圈介面）與「平台層」（Linux：stdin/stdout 行式訊息；ESP-IDF：直接呼叫 node_core 的本機能力表＋BorrowLink）。`runtime/lua/*.lua`（weave、layout、layout_panels）兩邊用同一份檔案，嵌進韌體。Hub 上跑的 app 和裝置上跑的 app 用同一組測試驗。**不准**為裝置另寫一份 weave.lua。
2. **能力解析：綁定只有 Hub 一個主人，本機優先是綁定規則的一部分**。
   - 連得到 Hub 時：裝置把 app 的 `needs` 交給 Hub 綁定（同 DESIGN 4.2 的規則），規則多一條「app 跑在哪個節點，就優先綁那個節點自己的提供者」。`count = "all"` 的意思兩邊相同（池子裡所有符合的）；要只用自己的螢幕，app 照現行做法在 needs 裡限定（例如綁定目標節點），不新增只有裝置才有的寫法。
   - 連不到 Hub 時：用上次的綁定結果裡**屬於本機的那部分**；本機沒有的能力回「離線」狀態（不是 crash），由 app 決定顯示什麼。Hub 回來後重新綁定，app 收到重新連上的事件。
   - 本機呼叫和遠端呼叫的回傳形狀完全一樣。
   - **本機螢幕歸前景 app 獨占**。Hub 上跑的 app 若綁到這台的 `display.scene`，它在主畫面上顯示成一個「遠端 app」項目，被點開成為前景時，它送來的場景才上螢幕；不是前景時，它的 show 照收照回成功但不畫（存最後一張，點開時直接顯示）。
3. **app 的身分**：裝置上的 app 向 Hub 綁定或呼叫時帶 `app id`、`version`、`contract_version`。Hub 記錄「哪個 app 的哪個版本裝在哪台」。從 SD 直接拷進去的 app，第一次連上 Hub 時登記，照 DESIGN 4.5 的權限規則（依 needs 推導、四類各自「自動／先問我」）走一樣的詢問；權限檢查以 app 為單位，不是以節點為單位。同一個 app 可以同時在 Hub 和裝置上各跑一份，是兩個安裝，各自綁定；Hub 推送安裝到裝置時不會自動停掉 Hub 上那份（要停由 owner 或安裝指令明說）。
4. **一次一個前景 app**（PDA 的用法）。主畫面（內建 app）列出已安裝的 app；HOME 虛擬鍵永遠回主畫面（由系統攔截，app 拿不到）。背景 app 第一版不做，但 runtime 介面不擋（見 §9）。
5. **沙箱與失敗隔離**：每個 app 一個 Lua state，heap 上限（PSRAM，預設 2MB，可在 app.toml 宣告、上限由系統設定）、每輪事件 CPU 時間上限（指令計數 hook）、沙箱同 Hub 版（不開 io/os/package/debug，require 只能讀自己的目錄）。超限或錯誤 → 停掉該 app、回主畫面、顯示錯誤一行、寫進遠端 log；系統不重開機。
6. **中文離線顯示**：裝置本機提供 `raster.text`（同一個契約，不新增方法），字型檔放 SD `/system/fonts/`（之後），備用字型（常用字，16／28 px 與大數字）**編進韌體映像**（不放 flash `sys` 分區：韌體 OTA 只寫 app 槽，`sys` 分區的內容無法經 OTA 送達，也無法跟著回滾），SD 不在也能顯示主畫面。Hub 版 `raster.text` 照舊；綁定時本機優先。字型與授權由 builder 挑（要可再散布，如 Noto Sans CJK／思源黑體的點陣化版本），寫進 `LICENSE-font`。這修正 ADR-0013「中文一定由 host 點陣化」：改成「由 `raster.text` 能力點陣化，提供者可以是 host 或裝置」，DESIGN.md 同步改。
7. **app 的資料與設定：沿用既有的 `weave.store`、`weave.settings`，不新增能力**（一件事一個主人）。裝置端 runtime 提供同一份 API、同樣的上限（目前每 app 256KB JSON），存在 `SD:/appdata/<app名稱>/`（SD 不在時存 `sys` 分區）。app 在哪裡跑，它的 store 就存在哪裡，不雙向同步。`weave.settings` 在裝置上由兩個來源寫入：Hub 的 `weave set`（經 BorrowLink 推給裝置）與裝置的設定頁；主機-board 用的 `weave.settings` 因此一行不改就能跑。
8. **app 安裝**：兩條路，結果都是 `SD:/apps/<名稱>/`。(a) 插卡前在電腦上複製；(b) Hub 推送：Hub 經 BorrowLink 傳整個發布單位（沿用 DESIGN 4.5 的發布契約與版號），裝置寫到暫存目錄、驗 sha256、整個換上（舊版留一份 `.prev`，可退回）。app 安裝**不是**韌體 OTA，不碰任何 app 分區。
9. **顯示刷新策略**沿用現有通用的 partial／full 決策（node_core 的 refresh 決策、殘影債的 `ghost_hard`／`ghost_low` 板子選項，見 docs/design/metalio-ui.md），SSD1677 支援局部刷新；初值由 builder 依實機殘影決定，寫進 toml。觸控互動要的是「點了馬上有反應」，翻頁用局部刷新；殘影靠債管，搭大更新一起整頁，沒有固定次數。

### 4.2 電源

這台是互動型的，不是 E1002 那種信箱模式：
- 使用中：CPU 照負載調頻，Wi-Fi 省電模式。
- 閒置 N 分鐘（預設 3）：畫面保留最後一頁（或待機頁），ESP32 進 light sleep，觸控、POWER、音量鍵可喚醒，喚醒後**不重開機、app 狀態還在**（待機頁要把下方的滑桿往右滑才解鎖，見 §11-10 與 [docs/design/metalio-ui.md](docs/design/metalio-ui.md)）。
- 再閒置 M 分鐘（預設 30）：深睡；喚醒＝重開機，回主畫面（app 自己用 weave.store 存狀態）。
- 插 USB 時不深睡。
- 這些數字放系統設定（粗粒度三檔即可），不放在 app。

### 4.3 網路與借網路

- **Wi-Fi**：主要。設定方式由 builder 選最簡單可靠的（例如：Hub 經 USB 寫入、或主畫面設定頁輸入；不做原廠那套 AP 配網），寫進 board-bringup 筆記。
- **4G**：EC718PM 走 PPP 或模組的 UART 乙太網路模式成為一個 esp_netif；**優先用實體卡槽**，卡槽沒卡才試內建卡（內建卡在台灣會被拒，不可以一直重試耗電：被拒後退避，最長每小時一次）。Wi-Fi 在就不開 4G（省電）。4G 驅動的通用部分（AT 通道、PPP、註冊狀態機）若換專案也能用 → 依 4.6 判斷規則評估是否進 Molt，**放錯層由 `tests/test_firmware_layers.py` 抓**。
- **eSIM 檢查**（唯讀）：韌體提供一個除錯指令，對內建卡發 `AT+CSIM` 選 ISD-R（`A0000005591010FFFFFFFF8900000100`），回報它是不是可寫入的 eUICC 和 EID。只讀，不寫任何東西。結果回報給 owner 決定。
- **借網路（borrow net）**：照 BorrowLink PROTOCOL.md §16 的順序在**上游 repo**補完 step 4（ESP-IDF BLE GATT adapter、bonding、discovery beacon）與 step 5（HTTP profile），附 golden vector 與 host 測試；edgeweave 只更新子模組指標。裝置端 `net.http` 能力的提供者依序選：自己的網路（Wi-Fi／4G）→ BorrowLink HTTP profile（向連著的 Host 借）。app 只用 `net.http`，不知道走哪條。
  - **代為上網的一端是 Hub**（`link/` 的 Python 實作，一件事一個主人，不另做一個 Linux Host 程式）。它代送的請求套用 `network` 權限類別（以 app 為單位，見 3a），並有每次請求的大小上限與逾時。
  - **驗收要真的走 BLE**：Wi-Fi 和 4G 都關掉時唯一的路是 BLE（裝置 GATT ↔ 主機的 BlueZ ↔ `link/`）。TCP stream binding 上的 HTTP profile 只用在 host 測試與互通測試。BLE 的連線參數與耗電照 BorrowLink §15.2 實測後寫回上游。
  - 手機當 Host 是 DESIGN P4／手機助理的事，不在這份。

### 4.4 Molt 與救援

- 分區（16MB，builder 依實際大小調，原則不變）：`nvs`、`otadata`、`phy_init`、**`factory`（救援映像）**、`ota_0`、`ota_1`、`sys`（內建 app＋備用字型，FAT 或 littlefs）、`coredump`。Molt 要求兩個 OTA 槽或一槽＋factory；這裡兩者都有。
- **救援映像**是同一份原始碼的精簡建置（只有 Wi-Fi＋BorrowLink＋Molt 收 OTA＋畫面顯示「救援模式」），開機開不起來時回到它，Hub 可以推新韌體進去。
- 遠端 log、reset reason、boot 次數照 Molt 現有做法（RTC 記憶體環形緩衝）。
- **必須在真機演練**：正常 OTA（v0.1.0→v0.1.1）、壞映像被拒、新韌體開不起來時自動回滾、從 factory 救回。DESIGN 現況寫著「Molt 救援演練尚未在真機觸發過」——這台要把它補上，結果寫回 DESIGN.md。

### 4.5 原廠程式碼怎麼用

[CZ] 是 MIT，可以直接沿用**驅動層級**的程式（SSD1677 初始化／LUT／局部刷新、CST816S、TCA9555、BQ27220、CX25601N、PCF8563、EC718PM AT 指令、SDMMC 設定）。沿用的檔案保留原作者版權聲明，在 `firmware/idf/metalio/SOURCE.md` 列出每個檔案的來源路徑與 commit。**不沿用**原廠的 Application、LVGL、畫面、雲端、PowerPolicy 上層邏輯——那是它肥的地方。

## 5. 分塊（各自 worktree／branch，`make test` 全過才算完成）

| 塊 | 內容 | 碰真機 | 依賴 |
|---|---|---|---|
| M1 板子與底層 | `boards/metalio-e-ink4.toml`、`weave device` 認得 `metalio`、IDF 專案 `firmware/idf/metalio`、驅動、分區、開機序列、本機能力（display、touch、button、battery、haptic）、電源三段 | 會 | — |
| M2 裝置端 runtime | weave_rt 拆可攜核心／平台層、ESP-IDF 元件、本機優先解析、沙箱上限、前景 app 切換、主畫面與設定（內建 app） | 會（M1 之後） | M1 介面 |
| M3 app 安裝與資料 | 裝置端 `weave.store`／`weave.settings`、SD app 載入、app 身分登記與權限、Hub 推送安裝與退回 | 會 | M2 |
| M4 中文離線 | 裝置端 `raster.text`、SD 字型＋sys 備用字型、ADR-0013 修正 | 會 | M1 |
| M5 網路 | 4G netif、卡槽優先與退避、eSIM 唯讀檢查、`net.status` | 會 | M1 |
| M6 借網路 | BorrowLink 上游：GATT adapter＋HTTP profile；edgeweave：`net.http` 提供者順序、Linux Host 互通 | 會 | M1（上游部分不用） |
| M7 Molt 演練 | factory 救援映像、四種 OTA 情境真機演練、DESIGN.md 更新 | 會 | M1 |

順序建議：M1 → (M2、M4、M5、M7 平行) → M3 → M6。M6 的上游部分（純 C、host 測試）可以一開始就平行做。

**真機規矩（同 SPEC-E1002 A6）**：寫手寫完、`make test` 全過、`bin/weave device build metalio` 建得起來就停，回報給主控者；燒錄、OTA、讀序列埠由主控者執行。

## 6. 給 SPEC-PIM 預留的（這份不做，但不能擋）

- 行程（Google 行事曆）、待辦、記事由 主機提供成能力（例如 `pim.*`，在 SPEC-PIM 定義），PDA app 和手機助理都是它的端。
- 這份要保證：app 能用 `weave.store` 存離線快取；能力斷線時 app 拿到離線狀態而不是當掉；Hub 回來後 app 收得到「重新連上」事件可以補同步。

## 7. 驗收（全部要真機證據：節點 id、boot id、讀回的 framebuffer）

1. 開機到主畫面 ≤ 數秒（builder 量實際值寫進回報），主畫面讀回的 framebuffer 正確。
2. 把一個現成的儀表板類 app（Hub 上已經在跑的那種）**一行不改**複製到 SD，在裝置上跑起來，畫面與 Hub 上跑的版本一致（同一份場景 sha256，或說明差在哪裡）。
3. 拔掉 Wi-Fi 後：主畫面、已裝 app、上次快取的資料、中文都照常顯示。
4. 寫一個故意無窮迴圈／爆記憶體的 app：被停掉、回主畫面、系統沒重開。
5. Hub 推送安裝一個 app 的新版、再退回上一版。
6. 4G：插台灣 SIM 註冊成功並能 `net.http` 打一個公開網址；只有內建卡時被拒並正確退避（看 log 間隔）。
7. 借網路：關掉 Wi-Fi 與 4G，`net.http` 經 主機上的 BorrowLink Host 成功。
8. Molt：§4.4 四種情境全過。
9. 電源：閒置→light sleep→觸控喚醒後 app 狀態還在；深睡→喚醒回主畫面；量一小時待機耗電（電量計讀數）寫進回報。

## 8. 交給 builder 決定的（寫進回報即可）

分區實際大小、sys 分區檔案系統種類、字型選擇與字級、Wi-Fi 設定方式、局部刷新初值、Lua heap 與 CPU 上限的數字、4G 走 PPP 還是 UART 乙太網路模式、主畫面版面（先 `weave mock` 給 owner 看再寫）。

## 9. 還沒定、之後再說的

- **4G 時怎麼連回 Hub**：ESP32 跑不了 Tailscale；要嘛開一個對外入口（安全性要 owner 決定），要嘛只在家用。owner 目前不帶出門，先不做。
- 背景 app（例如待辦提醒震動）：runtime 介面不擋，等 SPEC-PIM 有需求再開。
- 這台當 BorrowLink Host、把自己的 4G 借給其他節點：協定上可行，這次不做。
- SD 當 USB 隨身碟（方便從電腦拷 app）：和燒錄口互斥，之後看需要。

## 10. 設計時的判斷（主控者的決定，owner 可改）

builder check（2026-11-23）提出的四個問題，依現有原則由主控者決定，已寫進上面各節：
1. 綁定只有 Hub 一個主人，「app 在哪個節點跑就優先綁該節點」是綁定規則；`count="all"` 兩邊同義；本機螢幕歸前景 app 獨占，Hub 上的 app 在主畫面顯示成「遠端 app」（§4.1-2）。
2. 裝置上的 app 帶 app id／版本／契約版本；權限以 app 為單位；SD 拷入的 app 第一次連上時登記並走同一套權限詢問（§4.1-3）。
3. 借網路由 Hub `link/` 代送、套用 network 權限；驗收真的走 BLE（§4.3）。
4. 不新增 `storage.app`，沿用 `weave.store`／`weave.settings`（§4.1-7）。

## 11. 2026-11-23 owner 追加（介面設計稿之後）

介面的版面以設計稿為準（`weave mock` 出圖時對照）。**介面細節（每頁用途與版面、按鍵對照、手勢常數、刷新策略、參考圖）只寫在 [docs/design/metalio-ui.md](docs/design/metalio-ui.md)；這份 spec 只留決策。**

1. **底層的相容與擴充性要高**（owner：「系統底層相容拓展性要高」）。具體做法：
   - **系統 app 也是 Lua app**：主畫面、設定、通知、裝置、待辦、閱讀的介面層都寫成 app（放 `sys` 分區，SD 上同名的新版優先），換介面不用改韌體。韌體只留驅動、能力提供者、runtime、Molt、BorrowLink。
   - **驅動照能力登記**：板子層每個周邊是一個「能力提供者」，開機時登記進本機能力表；加一種周邊＝加一個提供者＋（需要時）在 `contract/capabilities.toml` 加一段，runtime 與 app 不動。同一份韌體骨架要能換到下一塊板子（只換板子層與 `boards/*.toml`）。
   - **契約有版本**：`contract_version` 寫進 app.toml 與節點宣告；runtime 遇到不認識的新方法回「不支援」而不是當掉，舊 app 在新韌體上照跑。
   - 測試要守住：拿掉任一個選用周邊（例如 4G、SD）時系統照常開機、對應能力不出現。
2. **LVGL 待定，先做試驗（M0）**：在真機用現有場景渲染器排一頁中文長文、量翻頁時間與記憶體，再決定要不要引入 LVGL 或只補渲染器（點選判定、局部刷新區域、長文排版）。試驗結果寫回本節後才開始 M2。原則不變：app 只有一種寫法、模擬器與真機一致。
   - **結論（2026-11-24 真機 M0）：不用 LVGL。** 600 字一頁排版＋渲染約 58 ms（門檻 300 ms）、內部 RAM 剩 241 KB（門檻 60 KB）；翻頁時間由面板決定（整頁 1.02 s、局部 0.56 s）。數字見 `docs/metalio-m0-bench.md`。M2 照現有渲染器補點選判定、局部刷新區域、長文排版。
3. **閱讀（非必須，排在後面）**：主要讀網頁文章。流程：手機分享網址 → 主機抽正文、轉成裝置用的分頁格式 → 推到 SD → 閱讀 app。分頁排版用系統內建的 C 引擎（新能力，契約另定），閱讀進度用 `weave.store`。原廠的轉檔工具（MIT）可參考。
4. **底部三鍵善用，不在螢幕上重畫**：左（橘色圓鍵）＝回主畫面（長按＝通知）、中與右（灰色膠囊）＝全域的上一頁、下一頁（owner 2026-11-24：系統層不再有長按的額外功能，細節操作由各 app 自己定義，用 `sys.softkeys` 設標籤，系統在螢幕最下緣對著那顆鍵印出功能）；音量鍵預設翻頁。**側上鍵固定是個人助理**（owner 2026-11-24，取代原本的「重新整理」與設定裡的「側上鍵」選項）：按下打開 id 為 `assistant` 的 app，沒安裝就什麼都不做；手動全刷改成設定頁的「清除殘影」動作。左鍵、側上鍵與電源鍵永遠屬於系統，app 拿不到。只有 app 自己定義了鍵的功能時，才在螢幕最下緣對著那顆鍵印出功能。中、右鍵的實際順序要真機確認（原廠說明圖與程式碼不一致）。按鍵對照與每頁版面見 [docs/design/metalio-ui.md](docs/design/metalio-ui.md)。
5. **設定**：一層選單＋子頁（網路、按鍵、顯示、省電、通知、App、系統與更新），每項只有幾個大選項。
6. **通知列表**：系統內建，狀態列有鈴鐺與數字。只有「需要決定」會震動。手機的私人通知不傳過來。通知來源走能力（契約另定），不寫死來源。
7. **裝置 app（控制 BorrowLink 裝置）**：列出能力池裡的所有節點（在線／在睡），點進去依該節點**宣告的能力**自動產生操作（換場景、換頁、叫醒…），不為每種裝置另寫。也顯示「附近有新裝置想加入」。用到 control 權限時照四類權限設定。
8. **關機畫面沿用原廠的概念**（owner：「原版韌體的關機畫面蠻不錯的，可以整合進來，但是把他們的 QR code 拿掉」）：關機後畫面留著一張按鍵說明圖，每顆實體鍵（右側四顆、底部三顆）旁邊印出**我們的**用途，原廠兩個 QR code 與品牌字樣拿掉。這張圖由系統在關機前現畫（內容會變），不是固定圖檔；按鍵用途改了，關機圖跟著變。版面（座標以原廠圖為參考，真機核對）見 [docs/design/metalio-ui.md](docs/design/metalio-ui.md)。
9. **系統設定與 App 設定分開，共用一套宣告式接口**（owner：「app 自己的設定跟系統設定區分好，看是要共用接口還是各自設定」；主控者的決定，owner 可改）：
   - **系統設定**只管整台機器的事：網路、按鍵、顯示、省電、通知、App 管理、系統與更新。
   - **App 的設定**由 App 在 `app.toml` 宣告（例如 `[settings.sort] kind="choice" options=["到期日","加入順序"] default="到期日"`；種類只有 choice／toggle／number／text 幾種），**畫面由系統統一畫**，App 不自己做設定頁。值照舊經 `weave.settings` 讀，改了發事件給 App。好處：每個 App 的設定長得一樣、App 當掉也改得了、主機和手機能用同一份宣告代改（沿用 `weave set`）。
   - 兩個入口到同一頁：App 標題列的齒輪、系統設定 › App › 某個 App。同一頁最下面列出該 App 的**權限**（連網路、發通知、控制其他裝置），由系統管、App 改不了。
   - 例外出口：真的需要特殊設定畫面的 App 可以宣告一個自訂頁，但預設不用。
   - 契約：`app.toml` 的 settings 宣告格式寫進 weave-app skill 與契約說明，Hub 端的 `weave set` 也照同一份宣告驗證。
10. **首頁改成「小工具」，App 清單分開**（owner 不確定哪種 UX 最好，主控者的建議，owner 可改）：
   - 首頁＝今天要看的東西：一格一格的小工具（整排或小格兩種大小，兩欄排列），由各 App 提供。首頁按「下一頁」到「全部 App」清單；左鍵永遠回首頁。
   - **小工具採「快照」模式**：App 有新資料時發布一張小工具畫面（場景片段＋大小），系統只負責排版和顯示最新那張。不需要讓每個 App 在背景常駐跑，耗電低、墨水屏只局部刷新有變的格子。App 沒在跑時，首頁照樣顯示它最後一張快照（標出時間）。
   - 遠端 App（在 主機上跑的）也能發小工具，離線時顯示最後一張並標灰。
   - 長按首頁空白處進「編輯首頁」：排順序、拿掉、加入；也可以從 App 的設定頁選「放在首頁：不放／小格／整排」。
   - 待機畫面沿用首頁的小工具（凍結最後狀態，字放大），不另外做一套。
   - **首頁改成三欄 pivot（owner 2026-11-24 決定，還沒實作）**：通知｜首頁｜App 三個面板並排，橫滑換面板，開機停在中間的首頁，左鍵永遠回中間；設計寫在 [docs/design/metalio-ui.md](docs/design/metalio-ui.md) 的「Home pivot」。
   - **待機畫面只有把下方的「滑動解鎖」滑桿往右拖到底才解鎖**（owner 2026-11-24 實測：輕點太容易誤觸，原本的往上滑改成看得見的滑桿，比較直覺；實體鍵照舊）；首頁日期行右端有「設定」按鈕，一下開設定。手勢規則與常數、每頁版面等介面細節見 [docs/design/metalio-ui.md](docs/design/metalio-ui.md)。
11. **功耗自動優化**（owner：「系統功耗看能不能做到自動優化」）：省電設定多一檔「自動（預設）」，由系統依實際使用自己調，規則用程式寫（不用 LLM），每個調整都可以從設定頁看到「為什麼」：
   - **依使用習慣調待機時間**：記錄「進待機後多久又被叫醒」。常常馬上被叫醒 → 延長待機前的時間；長時間沒人用 → 縮短，並更早進深睡。
   - **依資料變化調同步頻率**：每個資料來源（待辦、行程、主機、小工具）記錄最近幾次同步有沒有新內容，沒變就把間隔拉長（有上下限），有變就縮短；Hub 主動推送時立刻同步，不靠輪詢。
   - **無線電用完就關**：沒有待送／待收的東西就關 Wi-Fi（沿用 network grace），4G 只在 Wi-Fi 不在時開，被拒註冊時退避。
   - **依電量分段**：低於 20% 自動進省電（同步間隔加倍、首頁小工具只在打開時更新），插電時取消。
   - **刷新**：局部／全刷由現有決策處理；只重刷有變動的小工具格子。
   - **耗電帳**：記錄每個 App 與每項系統工作造成的喚醒次數、刷新次數、無線電開啟時間，設定 › 省電 顯示「最近 24 小時誰最耗電」，並在「量一小時待機耗電」的驗收裡用電量計讀數校正。
   - 這一套放在系統（不是每個 App 各自做）；App 只宣告「我的資料多久需要更新一次」（`app.toml` 的 `[refresh] min_seconds`、`max_seconds`），排程由系統決定。
12. **商店 App**（owner 2026-11-24：「應該要安排上商店 app，然後預期要是可以透過個人助理 vibe app」，個人助理這部分先等）：裝置上有一個系統 app `appstore`，瀏覽主機提供的 App 並安裝、更新、移除、退回。主控者的決定（owner 可改）：
   - **目錄與安裝都歸主機**（一件事一個主人）：主機從它的 App 來源（範例、工作區、外掛的 App 來源）整理出這台裝得了的清單；裝置只負責顯示與送出請求。安裝走 §4.1-8 的推送安裝（APP-3），不另開一條路。
   - 權限在安裝時照 §4.1-3 的「自動／先問我」問；系統 app 不列在商店、不能移除。
   - **為個人助理 vibe 預留**：vibe 出來的 App 就是工作區裡的一個 git repo，進工作區即出現在商店（新的 commit＝有更新）；之後的個人助理呼叫同一組目錄／安裝方法，不另做安裝通道。
   - 介面先上設計畫布（`Store`）給 owner 確認再實作。
