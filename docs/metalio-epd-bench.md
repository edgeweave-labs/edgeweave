# Metalio 電子紙刷新量測（EW_EPD_BENCH）

給主控者上機用。這個量測回答兩件事：**每一種刷新模式要多久**、**局部刷新累積的殘影洗不洗得乾淨**。原廠 SSD1677 驅動有五種模式（FULL、FULL_FAST、PARTIAL、STANDBY、GRAY），
我們全部移植了（`firmware/idf/metalio/components/metalio_board/SOURCE.md` 偏差 33–38）；局部刷新現在只送改變那一塊的 RAM 視窗。局刷的 BUSY 由波形決定、和面積無關，
所以**快不快看這裡量到的 `busy_ms`**，視窗省下的是 `send_ms`、`rotate_ms`。

## 建置與執行（只有主控者燒錄；量測映像帶 sdk_opts，不能公告成 OTA）

```
bin/weave device build metalio --sdk-opt CONFIG_EW_EPD_BENCH=y
bin/weave device flash metalio --after watchdog_reset      # 平常的燒錄指令與參數照舊
bin/weave device log metalio   （或序列埠 log，過濾 epd_bench）
```

量測在節點啟動之前跑，約 3 分鐘；跑完一行 `epd_bench: done`，節點才繼續開機。全程 log tag 是 `epd_bench`。想比優化檔，量測本身已經多量一輪（`_opt` 結尾的項目），不用另外建置。

## 讀數字

每一行是一次量測：

```
item=<項目> run=<第幾次> mode=<實際模式> win=<送出的視窗，面板像素> send_ms=… busy_ms=… prep_ms=… rotate_ms=… total_ms=… rc=0
```

| 欄位 | 意思 |
| --- | --- |
| `busy_ms` | 面板真正在刷新（BUSY 腳為高）的時間；這是使用者看到「閃一下」的時間 |
| `send_ms` | 送資料與命令（SPI、載入 LUT；不含 BUSY） |
| `prep_ms` | 上一次局部刷新留下的 RAM 收尾（下一次局部前才做；見偏差 35） |
| `rotate_ms` | 直向畫面轉成面板格式（只轉視窗） |
| `total_ms` | 整個 `display_present` |
| `rc` | 0 成功；非 0 之後的項目不可信（log 會有 `BUSY still high` 或 `refresh failed`） |

項目：`full`（0xC7）、`fast_full`（FULL_FAST 0xD7）、`standby_full`（STANDBY，和 full 同一個命令）、`partial_whole`（整面板局部）、`partial_line`（480×40，一行字）、
`partial_quarter`（240×400）、`partial_half`（480×400）、`gray`（4 灰）。`_opt` 結尾的是優化檔（0xC4／0xCC）。每項做 3 次；第 1 次局部前面有一次不計的 `setup` 整頁。

判讀：
1. `fast_full` 的 `busy_ms` 比 `full`（目前約 1020）小多少？不到兩成就沒有「快速」的價值（板子 toml 的 `clean_fast` 可改成 false）。
2. `partial_*` 的 `busy_ms` 應該都接近（約 560）；`send_ms`、`rotate_ms` 隨視窗變小。`partial_line` 的 `win=` 應該是 `40x480`（面板 x 方向＝場景 y，對齊 8）。
3. `_opt` 項目的 `busy_ms` 比預設少多少？少很多又畫面沒變差，再考慮開 `METALIO_EPD_OPT_PATH`；少不到 50 ms 就不值得（類比常開有風險）。
4. `prep_ms`：局部連續做時第 2 次起才有值；小視窗應該是個位數毫秒。
5. log 裡不應該有 `BUSY still high`、`failed`。

## 鬼影圖（拍照）

量測最後畫一張鬼影測試圖：**上方 0–119（直向座標）是從不動的參考帶，左半黑右半白；下方是 40 像素棋盤**，每次局刷把整塊棋盤反相（最容易累積殘影的情況）。三個階段，每個階段後 log 印 `PHOTO …` 並等 30 秒，這 30 秒內拍：

| 照片 | 畫面 | 要看什麼 |
| --- | --- | --- |
| A | 10 次局部刷新之後（棋盤回到初始樣子） | 反相過的格子有沒有留下上一張的影子（灰色邊、淡淡的反相格）；參考帶的白色有沒有發灰 |
| B | 再一次局部刷新＋一次**快速整頁**（同一張畫面） | 影子有沒有被洗掉；和 A 比 |
| C | 一般整頁（參考） | 乾淨的樣子；B 要接近 C |

拍照：鏡頭正對面板、環境光均勻、不要開閃光燈、三張同一個距離與曝光；黑白格交界與參考帶白色區域一起入鏡。判斷標準：
- A 有明顯影子、B 幾乎看不到 → 快速整頁洗得夠，`clean_fast＝true` 是合理的；影子輕到看不出就可以把 `ghost_hard` 拉高（殘影債的單位是像素：棋盤每次反相，整個格子記 256，10 次＝2560；板子現在是 1024＝同一格整格互換 4 次，T9 的「少」＝2048）。
- B 還看得到影子 → 把 `clean_fast` 改成 false（用一般整頁洗），或調低 `ghost_hard`、`ghost_low`。
- A 就已經幾乎看不出影子 → `ghost_hard` 有調高的空間。
- 參考帶的白色在 A、B 都發灰或偏色 → 回報（可能是邊框波形 0x80 或 LUT 的問題）。

另外 4 灰（`item=gray`）之後有一張照片 D：四條由白、淺灰、深灰、黑組成的色帶（沿長邊）；淺灰與深灰要看得出層次。

## 量完之後

量測結束會把節點的存檔畫面（fbstore）寫成一張不可能是真場景的棋盤，節點開機後第一次刷新一定看得到差異、畫出自己的畫面，不會把鬼影圖留在螢幕上。
正式的映像用 `bin/weave device build metalio`（不帶 --sdk-opt）重建再燒。數字請貼回 `SOURCE.md`「還沒在真機驗過」第 22–26 項。
