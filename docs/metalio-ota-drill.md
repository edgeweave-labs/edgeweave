# Metalio E-Ink 4：OTA 演練清單（M7）

SPEC-METALIO §4.4 要求四種 OTA 情境都在真機演練過才算數：**正常更新、壞映像被拒、開不起來自動退回、從 factory 救回**。
這份文件是演練用的清單：每個情境有指令、預期看到什麼、怎樣算過；最後有結果表，由主控者上機後填。工具與韌體都已備妥（v0.2.4 起，外加 factory 救援映像）。

> 寫手（agent）只負責工具與這份清單，**不燒錄、不 OTA、不開序列埠**；下面所有 `--execute`、公告、重開機都由主控者在真機前做。
> 這塊板子燒完用 `--after watchdog_reset` 重開機（`hard_reset` 會停在 ROM 下載模式；`cli/device.py` 的 `reset_after` 已處理）。

## 名詞

- **OTA 槽**：`ota_0`、`ota_1`（各 0x380000）。Hub 推的更新只寫「目前不跑的那一個」。
- **factory**：0x20000 起、0x300000。放**救援映像**；Molt 永不寫它，OTA 也寫不到它。
- **救援映像**：同一份原始碼的精簡建置（`CONFIG_EW_RESCUE_IMAGE=y`）：只有 Wi-Fi、node_core（宣告 screen、sleep、fw、log）、Molt 收 OTA，
  畫面是全螢幕「救援模式 RESCUE」加版本、節點名稱、IP。節點名稱與金鑰和正常映像一樣，Hub 認得它。
  版號固定 `v0.0.0-rescue`：比任何正式版都舊，所以 Hub 一看到它就會把「公告的最新版」推進 OTA 槽。
- **演練映像**：只能用 `weave device ota publish --drill` 公告，版號一定是 `drill-…`；Hub 對每個節點同一個演練版號只推一次（演練版號解析不出版本，
  所以公告檔標 `drill: true` 才推；壞映像開不起來退回舊版、重連時不會再被推第二次）。正式公告（沒有 `--drill`）一律拒絕演練映像、帶 `--sdk-opt` 的建置、救援映像。

## 事前準備（一次）

1. 有已驗證的整顆 flash 備份（沒有就 `bin/weave device backup metalio --execute`）。
2. 建兩份**真值**映像（不是 `--test-values`；要連得上 Wi-Fi 與 Hub）：
   ```
   bin/weave device build metalio --fw-version v0.2.4            # 正常映像（build/fw/idf-metalio）
   bin/weave device build metalio --rescue                       # 救援映像（build/fw/idf-metalio-rescue，版號 v0.0.0-rescue）
   ```
   兩個都會印大小；主映像要 < 0x380000 且留 ≥ 256 KB 餘裕，救援映像要 < 0x300000（`--rescue` 超過會直接建置失敗）。
3. 公告正常映像：`bin/weave device ota publish --board metalio --version v0.2.4`。（節點要先在 OTA 槽跑著 v0.2.4：這一版的 OTA 由主控者照 T5 的真機驗收做。）
4. **把救援映像燒進 factory（唯一一次不經 OTA 的 factory 寫入，之後 factory 永不再寫）**：
   ```
   bin/weave device flash metalio --rescue --backup <備份檔> --execute
   ```
   這會：寫 factory（0x20000）→ 清 otadata（0x10000，0x2000）→ 逐位元組驗證 → `--after watchdog_reset` 重開機。不碰 bootloader、分區表、nvs、OTA 槽。
   不加 `--execute` 只印計畫。
   - 預期：otadata 空白，bootloader 開 factory → **畫面是「救援模式 RESCUE」＋版本 `v0.0.0-rescue`＋節點名稱＋IP**；Hub 偵測到節點版本比公告舊，自動把 v0.2.4 推進 `ota_0`，
     重開機後回到 OTA 槽。
   - 判定：`bin/weave device fw <節點> --wait 120` 顯示 slot＝`ota_0`、version＝`v0.2.4`；確認後 pending＝否。**這同時證明**救援映像開得起來、Hub 認得它、推得進 OTA 槽。
   - 上機要確認 13（`esp_ota_set_boot_partition(factory)` 在開了回滾的設定下能不能正常切換）在情境 4 做。

## 情境 1：正常更新

1. `bin/weave device build metalio --fw-version v0.2.5`（真值）。
2. `bin/weave device ota publish --board metalio --version v0.2.5`。
3. 節點下次連上 Hub 時被推送。看進度：`bin/weave device ota status`（state：downloading → rebooting）。
4. 預期 log（`bin/weave device log <節點>`）：寫入時 Molt 印 `writing … image into slot ota_1`；完成時節點印 `ota: verified, rebooting into new firmware`；
   新映像開機印 `running slot=ota_1 image=… pending_verify=1`，連上 Hub 並宣告成功之後印 `image marked valid; rollback cancelled`。
5. 判定：`bin/weave device fw <節點>`：slot 換了（`ota_0`↔`ota_1`）、version＝`v0.2.5`、**pending＝否**、rejected＝否；`weave device log` 看得到上一次開機的尾巴（遠端 log 跨重開機）。

## 情境 2：壞映像被拒（三種）

先有一份好的建置映像（情境 1 建好的 `build/fw/idf-metalio/edgeweave_metalio.bin`）。工具輸出映像加旁檔 `<輸出>.drill.json`（沒有旁檔的映像不是演練映像；有旁檔不帶 `--drill` 公告會被拒絕）：

```
/usr/bin/python3 tools/ota_drill.py corrupt        build/fw/idf-metalio/edgeweave_metalio.bin --out /var/tmp/drill-corrupt.bin
/usr/bin/python3 tools/ota_drill.py wrong-project  build/fw/idf-metalio/edgeweave_metalio.bin --out /var/tmp/drill-wrong.bin
/usr/bin/python3 tools/ota_drill.py truncated      build/fw/idf-metalio/edgeweave_metalio.bin --out /var/tmp/drill-trunc.bin
```

每一種都這樣公告（版號用 `drill-bad-1`、`-2`、`-3`，每個版號只會被推一次）：

```
bin/weave device ota publish --board metalio --image /var/tmp/drill-<種類>.bin --version drill-bad-<N> --drill
```

| 種類 | 壞法 | 預期被誰拒絕 | 預期 log（節點） | Hub 的 `ota status` |
| --- | --- | --- | --- | --- |
| `wrong-project` | 只改描述符裡的專案名 | Molt 在**第一塊**判頭（`ESP_ERR_INVALID_VERSION`），槽**還沒被抹** | `rejecting upload: Firmware is for a different project (project=… version=…)` | failed（`ota_write_failed`） |
| `corrupt` | 中段翻位元，全檔 sha256 照新的算（節點的全檔檢查會過） | 寫完後 Molt 的 finish 驗證（`esp_ota_end`） | `esp_ota_end rejected the image: …` | failed（`ota_finish_failed: boot partition not switched`） |
| `truncated` | 截掉尾巴，宣告大小照實 | 同上（映像不完整） | `esp_ota_end rejected the image: …` | failed（同上） |

判定（三種都一樣）：
- **slot 不變**（仍是原本的槽）、version 不變、**節點照常**（`weave pool` 還在、`weave shot` 讀得回畫面、遠端 log 讀得到）、沒有重開機（boot 序號不變）。
- 沒有把任何一個槽標成壞（rejected＝否；只有「開不起來退回」才會讓 rejected 變 true）。
- 每個演練版號公告後，`<state-dir>/firmware/ota-status-<節點>.json` 是 `failed`；同一個版號節點重連後 Hub 不再推（`drill_done`）。
- 另外驗：不帶 `--drill` 公告這三個檔案都被拒絕（`weave device ota publish --board metalio --image … --version v9.9.9` → 錯誤訊息提到 `--drill`）。

## 情境 3：開不起來，自動退回

1. 建演練映像（真值；`--sdk-opt` 打開「開機就 panic」，映像在 `build-info.json` 標出 `sdk_opts`，所以不能當正式版公告）：
   ```
   bin/weave device build metalio --sdk-opt CONFIG_EW_DRILL_PANIC_AT_BOOT=y --fw-version drill-panic-1
   bin/weave device ota publish --board metalio --drill
   ```
   （版號取自建置的 `drill-panic-1`；不加 `--drill` 會被拒絕。）
2. 節點被推送、寫入、finish、重開機 → 新映像開機就 `abort()`（panic）→ 還沒被確認就重開機，bootloader 把這一槽標成壞的、退回舊槽。
3. 預期：
   - 遠端 log 開機分隔行 `=== boot #N reset=panic kept=… ===`，保留的尾巴裡有 `EW_DRILL_PANIC_AT_BOOT: panicking on purpose (OTA drill)`。
   - 節點回到**原本的槽與版本**，Hub 重連。
4. 判定：`bin/weave device fw <節點>` 顯示：slot＝原本的槽、version＝`v0.2.5`（或演練前的正式版）、**rejected＝是**（另一槽被判定壞過）、pending＝否。
   `<state-dir>/firmware/ota-status-<節點>.json` 之後是 `drill_done`（不會再推一次演練版）。`weave device health`（T6 合併後）記到一次 `panic`。
5. 收尾：重新建置正常版（不帶 `--sdk-opt`；`bin/weave device build metalio --fw-version v0.2.5`），再用**正式版號**公告蓋掉演練公告
   （rejected 的痕跡會在下一次寫那個槽時清掉）。演練版公告留著不會再被推，但還是蓋掉比較乾淨。

## 情境 4：從 factory 救回

1. 確認公告的是正常映像（情境 1 的 `v0.2.5`），**想先看救援畫面的話**，先把公告檔挪開（不然 Hub 一看到救援映像就立刻推回去）：
   ```
   mv <state-dir>/firmware/latest-metalio-e-ink4.json <state-dir>/firmware/latest-metalio-e-ink4.json.hold
   ```
2. `bin/weave device rescue <節點>`（經 Hub 呼叫 `sys.firmware.rescue`；**節點先回覆，再切 factory，再重開機**）。
3. 預期：
   - 節點 log：`rescue: rebooting into the factory image`、Molt 的 `boot partition set to factory; reset to enter it`。
   - 重開機後畫面是「救援模式 RESCUE」＋`Version: v0.0.0-rescue`＋`Node: <節點>`＋`IP: …`。
   - `bin/weave device fw <節點> --wait 120`：**slot＝`factory`**、version＝`v0.0.0-rescue`。
4. 把公告挪回來（`mv … .hold` 回去；或重新 `weave device ota publish --board metalio --version v0.2.5`）→ Hub 自動把公告版推進 OTA 槽 → 重開機回到 OTA 槽。
5. 判定：`weave device fw <節點>`：slot 回到 `ota_0`／`ota_1`、version＝公告版、pending＝否；救援映像沒被改動（factory 永不寫）。
6. 上機要確認 13：`esp_ota_set_boot_partition(factory)` 在 `CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y` 下切得過去、救援映像開機後 Hub 認得它並推得進 OTA 槽——就是 3、4 兩步。
7. 另一個入口（T7 之後）：開機 5 秒內按住音量− 5 秒進救援模式，效果同上。

## 結果表（主控者上機後填）

| 日期 | 情境 | 映像／版號 | 預期 | 實際（log、`weave device fw` 的輸出） | 過／不過 |
| --- | --- | --- | --- | --- | --- |
| 11-24 | 0 救援映像寫進 factory、清 otadata、Hub 推回 OTA 槽 | rescue／v0.0.0-rescue → v0.2.1 | 開救援映像，Hub 推公告版 | `ota_status` from=v0.0.0-rescue to=v0.2.1 下載→rebooting→up_to_date；fw：ota_0、v0.2.1、pending 否 | 過 |
| 11-24 | 1 正常更新 | v0.2.1 → v0.2.2 | 換槽、確認 | fw：ota_1、v0.2.2、pending 否、rejected 否 | 過 |
| 11-24 | 2a 壞映像：wrong-project | drill-bad-1 | 第一塊被拒 | ota-status failed `ota_write_failed`；fw 仍 ota_1、v0.2.2、rejected 否 | 過 |
| 11-24 | 2b 壞映像：corrupt | drill-bad-2 | finish 驗證拒絕 | failed `ota_finish_failed: boot partition not switched`；槽與版本不變 | 過 |
| 11-24 | 2c 壞映像：truncated | drill-bad-3 | finish 驗證拒絕 | 同 2b | 過 |
| 11-24 | 3 開不起來自動退回 | drill-panic-1 | panic → bootloader 退回 | ota-status `drill_done`；fw：ota_1、v0.2.2、rejected 是、pending 否；`weave device health` 記到 1 次 panic | 過 |
| 11-24 | 4 從 factory 救回 | v0.0.0-rescue → v0.2.3 | `weave device rescue` → factory；公告新版後推回 | rescue 後 fw：factory、v0.0.0-rescue；公告 v0.2.3 後 fw：ota_0、v0.2.3、pending 否 | 過 |

另外：不帶 `--drill` 公告演練映像被拒（錯誤訊息要求 `--drill`）——過。
已知小瑕疵：`weave device health` 記錄 panic 時寫的「當時的韌體」是退回後讀到的版本（v0.2.2／ota_1），不是當掉的演練映像（記錄時節點已回到舊槽）。

全部過了之後，把 `DESIGN.md` 開頭狀態裡「Molt 救援演練」那句改成「已在真機演練（日期、結果見本文件）」。

## 這一版的限制（寫在這裡免得被當成漏掉）

- 「開得起來但連不上 Hub」這一波不加期限回滾（卡死會被 task watchdog 重開而走回滾）；要加期限得改 Molt 的確認政策，屬於之後。
- 救援映像只有 Wi-Fi 一條路：Wi-Fi 設定變了（換路由器）要用 USB 重燒救援映像（`flash --rescue`）。
- `weave device rescue` 需要節點醒著、連在 Hub 上（這塊板子是常連線）；連不上時只能用 USB（`flash --rescue` 會清 otadata，下次開機就是救援映像）。
