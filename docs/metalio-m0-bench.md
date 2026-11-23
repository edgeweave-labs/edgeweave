# Metalio M0 排版試驗：裝置上排一頁中文要花多少

SPEC-METALIO §11-2 的問題：**要不要用 LVGL？** 這份試驗給它一個數字。結論寫在本頁最後（主控者上機量完填）；寫手只負責程式與這份說明，**沒有在真機上跑過**，下面的「結果」整段是空的。

這是試驗程式，不是功能：程式碼在 `firmware/idf/metalio/main/m0_bench.c`，Kconfig `EW_M0_BENCH` 預設關（`n`），不進正式功能、不進預設映像。

## 試驗做什麼

在裝置上把下面固定的 600 字中文（含標點）做斷行、排成 480×800 的一頁，**每個字變成一個 mask 元素**交給場景渲染器（`scene/weave_scene.c`，和正式功能同一份）畫進 framebuffer，再交給板子層送到面板。分項計時（`esp_timer`，微秒，log 印毫秒）：

| 項目 | 量什麼 |
| --- | --- |
| `layout` | 斷行排版：逐字查字型、算行寬、換行、避頭點（標點不出現在行首，掛在上一行行尾）、組出 mask 元素陣列 |
| `render` | `weave_render`（先 validate 整份場景，再畫） |
| `rotate` | 直向 480×800 的 framebuffer → 面板橫向 800×480 的 1 bpp 緩衝（板子層 `ml_idx_to_panel`） |
| `send` | 整頁（第一頁，整頁刷新）與局部（第二頁，局部刷新）送出所花的時間，不含等 BUSY |
| `busy` | 等 BUSY 的時間（面板真正在刷新的時間） |

另外在試驗前後各記一次內部 RAM 與 PSRAM 的剩餘量與歷史最低值（`heap_caps_get_free_size`／`heap_caps_get_minimum_free_size`），看這一頁排版與渲染吃掉多少，以及 LVGL 值不值得這個成本。第二頁是同一段文字從第 7 個字開始（字數相同）再排一次、再局部刷新一次，用來量局部刷新的時間。

寫手只編譯，不燒錄、不讀序列埠。上機後的 log 一行一項，tag 是 `m0`，例如：

```
I (…) m0: glyphs=3000 font_px=20 text_chars=600 lines=27 page=1
I (…) m0: layout_us=… render_us=… elements=600
I (…) m0: page1 rotate_ms=… send_ms=… busy_ms=… mode=full
I (…) m0: page2 layout_us=… render_us=… rotate_ms=… send_ms=… busy_ms=… mode=partial
I (…) m0: heap_internal_free_before=… after=… min=…  psram_free_before=… after=… min=…
```

## 字型與授權

- 字型：**Noto Sans CJK TC Bold**（和 Hub 的 `raster.text` 同一個字型），Google／Adobe 的開源字型，授權 **SIL Open Font License 1.1**（可再散布、可修改、可內嵌在產品裡；不可單獨賣字型本身）。本機路徑 `/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Bold.ttc`（Fedora 套件 `google-noto-sans-cjk-fonts`，TTC 裡挑 `Noto Sans CJK TC` 那一個）。授權全文在 `firmware/fonts/LICENSE-font`；本 repo 不複製字型檔本身，只在建置時產生點陣子集（衍生物）。
- 點陣子集由 `tools/ewfont.py build --px 20 --set m0` 產生，格式是離線中文用的 EWF1（`firmware/ew_font` 讀）：**3,000 字、20 px、1 bpp**，每個字裁到墨的外框、字距取字型的整數字距。字集＝本頁的 600 字原文用到的字（一定在）＋ ASCII ＋ 常用全形標點，再從 Big5 第一字集（`0xA440` 起的 5,401 個常用繁體字，編碼順序）依序補滿 3,000 字。**這個補字不是依字頻挑的**：試驗只量排版與渲染的成本，字數對了、原文每個字都有就夠；真正的常用字表是離線中文（M4）的標準字集（`firmware/fonts/README.md`）。
- 這一頁的原文 C 檔由 `tools/ewfont.py m0-text` 從下面的標記區塊產生（本頁是唯一來源）。

## 原文（600 字，含標點，不含換行）

<!-- m0-text:start -->
電子紙是一種靠反射環境光顯示的螢幕，畫面一旦寫好，就算切斷電源也不會消失，所以特別適合長時間閱讀與資訊看板。它不像一般液晶需要背光，白天在戶外也看得清楚，眼睛比較不容易疲勞。缺點是刷新比較慢，整頁重畫需要一兩秒，而且重畫時會閃一下；局部刷新雖然快很多，卻會在畫面上留下淡淡的殘影，所以每隔幾次就要整頁洗一次。
這個小裝置把三吋多的電子紙放在手掌大的機身裡，前面蓋著一層玻璃，玻璃下緣有三個觸控按鍵，側邊另有電源鍵與音量鍵。主機板上除了無線網路與藍牙，還有電量計、充電晶片、加速度計與時鐘，記憶卡可以放進更多書籍與字型。我們的目標是讓它成為一本口袋裡的筆記本：行程、待辦、記事與家裡電腦的狀態，抬頭就能看見，不必打開手機。
要做到這一點，畫面上的中文必須排得又快又整齊。每一個字都要先找到對應的點陣，再依照行寬決定在哪裡換行，遇到標點符號還得避免它單獨出現在行首。排好之後，整頁交給顯示驅動，轉成面板需要的方向與格式，最後才真正開始刷新。這份文字就是用來量這整條路要花多少時間、佔用多少記憶體，量出來的數字會決定後面要自己寫排版，還是直接採用現成的圖形函式庫。
另外還有一件事不能忘：裝置不一定隨時連得上網路，所以排版用到的字型要放在機身裡，離線也能顯示。字型越完整，佔的空間就越大，常用的三千多個字已經能涵蓋日常讀寫，其餘的字再從記憶卡補。這些全部都得在耗電很低的前提之下完成，電池才能撐得過整整一個星期。
<!-- m0-text:end -->

## 怎麼跑

```sh
# 1. 建置（--sdk-opt 打開試驗；--test-values 用假值，只證明編得過、不能燒）。字型與原文會在建置時由 tools/ewfont.py 自動產生（要 /usr/bin/python3 的 Pillow）
bin/weave device build metalio --test-values --sdk-opt CONFIG_EW_M0_BENCH=y

# 2.（主控者）真值建置、燒錄、讀 log：看 tag m0 的那幾行
bin/weave device build metalio --sdk-opt CONFIG_EW_M0_BENCH=y
```

要用別的字型檔：改 `tools/ewfont.py build --font /路徑/字型.ttc`（目前只收 Noto Sans CJK TC Bold）。映像用了 `--sdk-opt` 之後，`build-info.json` 會標出 `sdk_opts`，`weave device ota publish` 會拒絕公告它（試驗映像不能當正式版推給真機）。

## 結果（2026-11-24 真機，owner 的 Metalio E-Ink 4，v0.1.0 board 層＋M0 映像）

| 項目 | 第一頁（整頁） | 第二頁（局部） |
| --- | --- | --- |
| 字數／行數／元素 | 600 字、28 行、600 個（避頭點 2 處、缺字 0、截斷 0） | 同左 |
| layout（µs） | 3,526 | 3,531 |
| render（µs） | 54,166 | 54,270 |
| rotate（ms） | 34 | 34 |
| send（ms） | 78 | 39 |
| busy（ms） | 1,020（整頁） | 561（局部） |
| 內部 RAM 剩餘（前／後／歷史最低） | 247,387／247,387／247,255 bytes | — |
| PSRAM 剩餘（前／後／歷史最低） | 7,836,084／7,770,544／7,770,544 bytes | — |

字型子集 3,000 字、20 px、1 bpp，點陣 178,100 bytes（放 flash）。原始 log：主控者本機 `/var/tmp/metalio-m0.log`（不進 repo）。

## 結論（2026-11-24）

**不用 LVGL。** 排版＋渲染約 58 ms（門檻 300 ms，約 1/5）；內部 RAM 剩 241 KB（門檻 60 KB），這一頁幾乎不吃內部 RAM，只用了 64 KB PSRAM。翻一頁的時間由面板決定（整頁 BUSY 1.02 s、局部 0.56 s），軟體佔不到一成，換 LVGL 也快不了。

M2 照現有場景渲染器補：點選判定、局部刷新區域、長文排版（斷行／避頭點這次試驗的寫法可沿用）。render 54 ms 是 600 個 mask 元素逐一 validate＋畫的成本，之後真要壓可以做「整段文字一個元素」，目前不需要。
