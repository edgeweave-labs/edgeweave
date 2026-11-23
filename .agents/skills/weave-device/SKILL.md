---
name: weave-device
description: 建置、燒錄、驗證 EdgeWeave 節點韌體（目前是 Waveshare ESP32-S3 電子紙 1.54G）時使用。所有操作只經過 bin/weave device，不直接用 esptool 或 idf.py flash；驗收要即時的節點 id＋boot id＋從節點讀回的畫面。
---

# 節點韌體（weave device）

節點韌體 = 可攜的節點核心（`firmware/node_core/`，Linux 與 ESP-IDF 同一份）＋平台層（`firmware/host/` 是 Linux 版、`firmware/idf/epd154g/` 是 ESP-IDF 版）。
韌體分層（板子層／兼容層／Molt／node_core 各管什麼、新能力放哪一層）見 [`DESIGN.md` 的「韌體分層與外部函式庫的規矩」](../../../DESIGN.md#46-韌體分層與外部函式庫的規矩owner-2026-11-19)：OTA 與遠端 log 的實作在 Molt，板子的 app_main 不碰。
行為規格：`SPEC-P3.md`、`docs/sleep-cycle.md`（醒來的流程）、`docs/auth.md`（區網認證）。

**板子**：`epd154g`（Waveshare 電子紙 1.54G）、`lcd349`（Touch LCD 3.49）、`e1002`（Seeed reTerminal E1002，7.3 吋六色電子紙）、`metalio`（Metalio E-Ink 4，3.97 吋單色電子紙＋觸控；USB 是內建 USB-Serial/JTAG、flash 16MB、MAC 前綴 `10:20:ba`；板子層沿用原廠驅動，來源與差異見 `firmware/idf/metalio/components/metalio_board/SOURCE.md`；`weave device --help` 的清單由 `cli/device.py` 的 `BOARDS` 產生）。
e1002 的 USB 是 CH340（`/dev/serial/by-id/usb-1a86_USB_Serial-…`，名字沒有 MAC，靠 BOARDS 的 `usb_by_id` 認，再用 chip_id 的 MAC 前綴 `68:9d:d2` 確認身分）、flash 32MB；它沒有「有線待命」，插著 USB 也走深睡循環，要讀 log 用 `weave device log <節點> --wait 秒`。
真值建置要 `~/.config/edgeweave/edgeweave-e1002-1.env`（metalio 是 `edgeweave-metalio-1.env`；欄位同 `config/edgeweave.env.example`，0600）；`--test-values` 不需要它。試驗用的程式用 `--sdk-opt CONFIG_X=y` 打開（例如 Metalio 的 `CONFIG_EW_M0_BENCH=y`）；帶了它的映像不能 OTA 公告。

新板子、新版次，或黑屏、只有背光、I2C NACK 這類「驅動說成功、硬體沒反應」的情況，先讀 [`board-bringup`](../board-bringup/SKILL.md)，以及它底下該板子的實測資料（例如 3.49 要先長按 PWR，面板才有電）。

## 鐵則

1. **一切經過 `bin/weave device …`。** 不要直接用 `esptool`、`idf.py flash`、`esptool.py`，不要猜 flash 位址。
   （原因：這塊板子 esptool 預設結尾的 hard reset 會讓它斷電、需要人按 PWR；`weave device` 的指令全部帶 `--after no_reset`，
   並且在寫入前先確認身分、先有驗證過的備份。）
2. **真機操作預設只印計畫。** `backup`／`flash`／`restore` 要加 `--execute` 才會真的動序列埠；先看計畫再決定。
3. **備份驗證過之前不寫入任何東西。** `flash` 與 `restore` 會檢查備份檔旁邊的 `.json`（`verified`、sha256、大小），不符就拒絕。
4. **假值建出來的映像不能燒。** `--test-values` 建的映像會被標成 test，`flash` 拒絕。
5. **驗收要即時證據，快取的不算。** 一定要有：節點 id、`boot_id`（每次開機都不同）、從節點讀回的畫面（`weave shot` 的像素 sha256，和模擬的比）。
   「燒錄成功」「重連成功」「送出成功」都不算驗收。模擬與主機（Linux 版 C 節點）的結果不可以說成真機結果。
6. **機密不進 repo、log、commit、回報。** Wi-Fi 名稱與密碼、節點金鑰只在 `~/.config/edgeweave/edgeweave.env`（0600）。
   不要去找或讀取真的 Wi-Fi 密碼；沒有檔案就明確報錯並請人放。燒進板子的映像內含它們，映像與 flash 備份都當機密。
7. 指令輸出預設只有摘要，完整 log 在 `out/logs/`，用 `grep` 依關鍵字讀，不要整份讀進來。

## 遠端更新與遠端 log（不用 USB 資料線）

```
bin/weave device ota publish --board lcd349      # 公告最近一次「真值」建置的映像（一種板子一份；映像的專案名要相符）
bin/weave device ota status                      # 公告版與各節點進度
bin/weave device log <節點名> [--follow]          # 經 Hub 讀節點的 sys.log（裝置 RTC 記憶體的環形緩衝：重開機／當機／深睡後還有上一次開機的尾巴，斷電才丟），不碰序列埠
bin/weave device log <節點名> --wait 600 [--follow] # 節點不在能力池就等它下一次出現；一出現先 node.sleep.hold 再讀
bin/weave device timeline <節點名> [--since 3h] [--until 時間]  # 讀 Hub 的 trace 檔：每次 check-in 的時間、醒來原因、開機原因（reset／boot）、電池 mV、在線多久，超過預期間隔 2 倍標空窗（含 Hub 自己沒在記錄的時間）；只讀檔
bin/weave device fw <節點名> [--wait 秒]           # 節點現在跑的韌體：槽（factory／ota_0／ota_1）、version、image、pending、rejected
bin/weave device build metalio --rescue            # factory 救援映像（另一個建置目錄；版號 v0.0.0-rescue；超過 0x300000 建置失敗）
bin/weave device flash metalio --rescue --backup <備份檔> [--execute]  # 救援映像寫進 factory、清 otadata（唯一一次不經 OTA 的 factory 寫入）
bin/weave device rescue <節點名>                    # 經 Hub 叫節點回 factory 救援映像（先回覆再切換重開機）；Hub 會把公告版推回 OTA 槽
bin/weave device ota publish --board metalio --image <壞映像> --version drill-bad-1 --drill   # 演練公告（tools/ota_drill.py 的壞映像、帶 --sdk-opt 的建置；版號只能 drill-…）；四個情境見 docs/metalio-ota-drill.md
```

**怎麼確認 OTA 真的生效**：`weave device fw` 看 `slot` 換了、`version` 是新版號、`pending` 在新版連上 Hub 後變否；`rejected` 為「是」＝有一個槽被 bootloader 判定過壞（更新曾被回滾）。
`image` 是映像自己蓋的版本字串（git hash），和發行版號 `version` 不同源——兩個發行版從同一個 commit 建置時 `image` 會一樣，不能拿它判斷有沒有更新。
節點沉默之後怎麼查：先 `weave device timeline <節點> --since 24h` 看最後一次出現的時間與電池，再 `weave device log <節點> --all` 看上一次開機的尾巴（`=== boot #N reset=<原因> kept=<行數> ===` 分隔行：power_on＝斷電、brownout＝電壓掉、panic／*_wdt＝當機、deep_sleep＝睡醒；斷電的話 log 會是空的、boot #1）。
每次開機的遠端 log（`weave device log`）也有一行：`firmware: fw_version=… slot=… image=… pending_verify=… previous_update_rejected=…`，
另有 Molt 的 `ota: running slot=… image=…`。

節點醒著才讀得到（深睡中 Hub 回 offline；插 USB 待命時一直醒著）。節點是一輪一輪連線的（有線待命時每輪結束就離開能力池；只有電源或電池時會深睡、只在醒來那一輪在線），
所以用 `--wait 秒`：一出現就 hold 住它（`--follow` 期間每 20 秒重新 hold、節點每醒一次也重新 hold），結束時放開（hold 改 1 秒，節點讀完就睡）；沒有 `node.sleep` 的節點只等它出現。OTA 的版本判斷只推「release 明確比較新」的版號（`--fw-version v0.1.1` 這種，`git-xxxx` 開發版不會被推）。
BLE 上傳 1 MB 映像（lcd349 約 1.05 MB）：2026-11-19 第一次真機實測約 90 秒（v0.1.0→v0.1.1）。下面是當初的估算：一塊約 3.8 KB（8 個 frame），共約 275 塊，每塊要等一次回覆（約 2 個連線間隔）和寫一次 flash；
最佳（連線間隔 7.5–15 ms、有 data length extension）約 40 秒，一般約 1–2 分鐘，最差（central 不肯縮短連線間隔、frame 被切成 27 bytes）約 3 分鐘；另加第一塊要抹整個槽的幾秒。
中途斷線：節點端的半份更新直接丟掉（舊版照常、factory 不動），下次醒來從頭再來；單塊逾時或回覆掉了則 Hub 依節點回報的 received 位置接著送（最多重試 3 次）。
新版第一次連上 Hub 並宣告後才算有效（`mark_valid`），否則下次重開機 bootloader 自動回滾；factory 分區永遠不寫。

## 流程

```
bin/weave device doctor                     # IDF 版本、工具鏈、序列埠權限、secrets 檔（只說有沒有，不印值）
bin/weave device build epd154g --test-values   # A 段：用假值確認編得過（不需要板子、不需要 secrets 檔）
bin/weave device build epd154g              # 用真的 secrets 檔建（B 段）
```

### B 段（板子接上 USB 之後；每一步留證據）

**A 段只跑過 `build`、`doctor`、`ports` 與各指令的「計畫」（沒有加 --execute）；`--execute` 的真機路徑還沒有在真的板子上跑過**（單元測試 `tests/test_device.py` 覆蓋計畫內容與拒絕條件，不碰序列埠）。第一次真的執行時，每一步都要看輸出、留證據。

```
bin/weave device ports                      # 看得到哪個序列埠（不開啟）。多塊板子時先確認是哪一塊：MAC 前綴 70:04:1d 是這塊電子紙
bin/weave device backup epd154g --port P            # 只看計畫
bin/weave device backup epd154g --port P --execute  # 讀整顆 flash 兩次、比對、寫 .json（verified）
bin/weave device flash epd154g --port P --backup out/backups/<檔>.bin            # 看計畫
bin/weave device flash epd154g --port P --backup out/backups/<檔>.bin --execute
bin/weave device restore epd154g --port P --backup out/backups/<檔>.bin          # 還原成備份當時的產品韌體（要不要做由 owner 決定）
```

這塊板子 `--after no_reset` 之後不會自己重開機：燒完要人按 PWR（或拔插 USB）才會跑新韌體。
板子不會一直在線（深睡）：讀回畫面的方法見 `docs/sleep-cycle.md`「驗收怎麼讀回畫面」（節點一出現就 `node.sleep.hold`，再 `snapshot`）。

驗收清單（SPEC-P3 B 段）：Hub 的能力池出現這個節點（`weave pool`：node id、boot id）；ai-quota 的畫面在面板上；
`weave shot` 的雜湊和模擬一致；量一輪醒著多久；睡眠期間序列埠安靜；到時間自己醒（boot id 改變）；按住 BOOT 進安全模式；
用備份還原得回產品韌體（owner 決定做不做）。模擬蓋不到、要寫明「沒量」的：深睡電流（沒有電表）。

## 常見錯誤

- `缺 secrets 檔／欄位／權限太寬`：照 `config/edgeweave.env.example` 補、`chmod 600`。
- 序列埠沒有權限：需要人把使用者加進 dialout／uucp 群組；不要自己用 sudo。
- 區網的 Hub：`bin/weave hub --listen-lan <區網位址>:<port>`；位址要寫具體的，不能是 0.0.0.0；Hub 所在的主機要用固定 IP。
- 板子沒反應：開機前按住 BOOT 會進 ROM 下載模式（應用程式不跑，這是救援路徑）；`factory` 分區不需要任何程式碼就救得回來。
