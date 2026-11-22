# apps：小專案放這裡

每個「讓某些裝置做某件事」的小專案就是這裡的一個資料夾。它們不是韌體，是送到 Hub 執行的 app，所以寫壞了不會弄壞板子，改完幾秒生效。

```
apps/<name>/
  app.toml     名稱、一句話說明、需要哪些能力、多久更新一次
  main.lua     邏輯（只用 weave.need() 拿到的能力，不寫任何板子的名字或尺寸）
  SPEC.md      這個 app 要做到什麼、怎麼驗收（給寫它的 agent，也給以後回來看的人）
  fixtures/    測試用的假資料（選用）
  design/      設計確認時的場景稿（`weave mock` 用的 JSON，選用）
  shots/       驗收時留下的畫面（模擬與真機分開放，檔名標明：mock-*＝設計預覽、sim-*＝模擬節點讀回、之後 hw-*＝真機）
```

規矩：

- 新的小專案用 `bin/weave app new <name>` 產生，不要手動複製別人的。
- 一個 app 一個資料夾，彼此不互相 `require`（沙箱的 `require` 只讀自己資料夾裡的 `.lua`，所以也做不到）；一個 app 內可以拆成多個檔案（例：`ui/keys.lua`，`require "ui.keys"`）。共用的東西放進 SDK（`weave.layout` 之類），或做成能力放回能力池。
- 需要新的資料來源（例如 host 的用量）時，做成一個能力提供者，並在 `contract/capabilities.toml` 定義；不要讓 app 自己去跑指令或連網。
- 每個 app 的 `app.toml` 要有 `summary`（一句白話）和 `tags`，之後的平台靠它們列清單；定時更新的 app 另有 `interval_minutes`，自己的設定放 `[settings]`。
- 時間相關的邏輯（輪詢、退避、強制重畫）要能快轉測試：用虛擬時鐘，不要真的等（見 `tests/support_aiq.py`）。

## 之後的平台

這個資料夾就是平台的內容來源。P5 的 Hub 網頁會直接讀這裡：列出所有 app（名稱、說明、最新畫面）、每個 app 現在裝在哪些裝置上、一鍵裝到其他符合條件的裝置、開關與更新頻率。到那時這裡的資料夾結構不用改；要分享給別人時，一個資料夾就是一個可以打包的單位。發布與安裝的契約（可分享先自用、版號用 `app.toml` 的語意版號 `version` 並記錄來源 commit、安裝前查能力相容／契約版本／權限宣告）以 `../DESIGN.md` 4.5 為準，既有 app 在第一次發布前補上版號。

目前的 app：

| app | 做什麼 | 狀態 |
| --- | --- | --- |
| `comfort` | 把一個節點的溫濕度顯示在所有螢幕上，按鈕換頁（P1 示範） | 實作中 |
| `ai-quota` | 把 host 的 AI 用量顯示在電子紙上 | 模擬版完成（設計圖、模擬驗收、真的 usage tool 跑過）；真機等 P2／P3 |
| `home-panel` | 家裡的儀表板：從 Home Assistant 讀溫濕度、空氣清淨機、燈，加 host 的流程與 AI 用量；資料整理在 `model.lua`，版面暫用 `bar_list`（等共用版面） | 模擬版（SPEC-E1002 C3）；版面待 owner 確認、真機未驗 |
| `countdown-days-screens` | 在所有螢幕上用大數字顯示離目標日期還有幾天 | 工作台的 vibe 迴圈用一句話做出來的（SPEC-VIBE 驗收）；只在模擬節點驗證過 |
| `layout-demo` | 用假資料示範 `weave.layout` 的整頁版面（相框、卡片格、主卡＋清單、橫條、今日），給設計確認與驗證用；版面由 `[settings] layout` 選 | 只在模擬節點驗證過；不是正式功能 |
