---
name: weave-device
description: 建置、燒錄、驗證 EdgeWeave 節點韌體（目前是 Waveshare ESP32-S3 電子紙 1.54G）時使用。所有操作只經過 bin/weave device，不直接用 esptool 或 idf.py flash；驗收要即時的節點 id＋boot id＋從節點讀回的畫面。
---

# 節點韌體（weave device）

節點韌體 = 可攜的節點核心（`firmware/node_core/`，Linux 與 ESP-IDF 同一份）＋平台層（`firmware/host/` 是 Linux 版、`firmware/idf/epd154g/` 是 ESP-IDF 版）。
行為規格：`SPEC-P3.md`、`docs/sleep-cycle.md`（醒來的流程）、`docs/auth.md`（區網認證）。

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
- 區網的 Hub：`bin/weave hub --listen-lan <區網位址>:<port>`；位址要寫具體的，不能是 0.0.0.0；host 要用固定 IP。
- 板子沒反應：開機前按住 BOOT 會進 ROM 下載模式（應用程式不跑，這是救援路徑）；`factory` 分區不需要任何程式碼就救得回來。
