# 給 agent 的技能（依任務載入）

每個技能是一個資料夾，裡面的 `SKILL.md` 只在做那類工作時才讀；規則不互相依賴。
技能裡寫的指令都是實際跑過的；還不存在的功能不會寫在這裡（寫了就是騙 agent）。

| 技能 | 什麼時候讀 | 狀態 |
| --- | --- | --- |
| [`weave-app`](weave-app/SKILL.md) | 要寫、改、驗證一個 EdgeWeave app（`apps/<name>/`） | P1 可用（設計確認、模擬驗證）；真機驗證 P3 才有 |
| [`weave-device`](weave-device/SKILL.md) | 要建置、燒錄、驗證節點韌體（`firmware/`、`bin/weave device`） | P3 A 段：build／doctor／ports 與真機指令的計畫可用；`--execute` 路徑還沒上過真機 |
| [`board-bringup`](board-bringup/SKILL.md) | 接一塊新板子／新版次，或驅動說成功但硬體沒反應（黑屏、只有背光、I2C NACK）；動任何腳位前先讀 | 方法＋已建檔板子（3.49 V2）；來自 2026-11-19 黑屏一整天的教訓 |

之後（還沒做，不要照著找）：新增一種能力（改契約、驗證規則、提供者要一起加）、環境安裝。
