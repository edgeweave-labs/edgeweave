# Metalio M0 排版試驗：裝置上排一頁中文要花多少

SPEC-METALIO §11-2 的問題：**要不要用 LVGL？** 這份試驗給它一個數字。結論在本頁最後。

這是一次性的試驗，**試驗程式已經移除**（它的結論已寫進 SPEC-METALIO §11-2；要重跑可以從 git 歷史取回 `firmware/idf/metalio/main/m0_bench.c`、Kconfig `EW_M0_BENCH` 與 `tools/ewfont.py` 的 `m0` 字集）。下面保留當時的做法與數字。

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
- 點陣子集用 `tools/ewfont.py` 產生（當時有 `m0` 字集），格式是離線中文用的 EWF1（`firmware/ew_font` 讀）：**3,000 字、20 px、1 bpp**，每個字裁到墨的外框、字距取字型的整數字距。字集＝本頁的 600 字原文用到的字（一定在）＋ ASCII ＋ 常用全形標點，再從 Big5 第一字集（`0xA440` 起的 5,401 個常用繁體字，編碼順序）依序補滿 3,000 字。**這個補字不是依字頻挑的**：試驗只量排版與渲染的成本，字數對了、原文每個字都有就夠；真正的常用字表是離線中文（M4）的標準字集（`firmware/fonts/README.md`）。
- 試驗用的 600 字原文（三段說明電子紙與這個小裝置，含標點與換行）不再保留；字數、行數與避頭點處數見下面的結果表。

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
