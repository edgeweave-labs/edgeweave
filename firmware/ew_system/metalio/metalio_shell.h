/* Metalio E-Ink 4 的 shell：系統層（firmware/ew_system 的 SDK 檔案）跑在這台裝置上所需要知道的一切（ew_shell.h 的資料）。
 * 系統層不認識這塊板子；板子層（firmware/idf/metalio/main）和主機模擬（tests/c/sys_host.c）把 EW_METALIO_SHELL 經 ew_sysplat.shell 交給 ew_system_new。
 *
 * 這裡有的：
 *   - 實體鍵的名字與編號（EW_PKEY_*）：蓋板三顆虛擬鍵由左到右、側邊兩顆音量鍵、側上鍵（個人助理）；電源鍵不在這裡（它只給電源政策，永遠到不了 app）。
 *     每顆鍵的用途表（預設與「音量鍵當自己的鍵」）、哪顆是系統的 HOME 與助理、軟鍵標籤的位置、救援組合鍵（音量－，開機後 5 秒內按下、按住 5 秒）。
 *   - 鎖定畫面的版面：時鐘區塊的座標與滑桿（EW_SLIDER_*；待機 app firmware/sysapps/standby/main.lua 照同一組數字畫，tests/test_ew_swipe.py 會比對）。
 *   - 電源政策的數字：待機分鐘、同步週期、深睡門檻、電量門檻、CPU 頻率；出處在 firmware/idf/metalio/components/metalio_board/SOURCE.md（偏差 41 是深睡）。
 * 480x800 的直向面板是這塊板子的事實（boards/metalio-e-ink4.toml 的 screen）：座標都以它為準。 */
#ifndef METALIO_SHELL_H
#define METALIO_SHELL_H

#include "ew_shell.h"

#ifdef __cplusplus
extern "C" {
#endif

/* 實體鍵：蓋板三顆虛擬鍵由左到右、側邊兩顆音量鍵、側上鍵（個人助理）。編號就是 ew_keys 表的索引。 */
enum { EW_PKEY_LEFT = 0, EW_PKEY_MIDDLE, EW_PKEY_RIGHT, EW_PKEY_VOL_UP, EW_PKEY_VOL_DOWN, EW_PKEY_SIDE, EW_PKEY_COUNT };

/* 滑桿的軌道（和待機 app 畫的一致）與手勢的門檻 */
#define EW_SLIDER_X 32
#define EW_SLIDER_Y 668
#define EW_SLIDER_W 416
#define EW_SLIDER_H 64
#define EW_SLIDER_MARGIN 24         /* 起點的垂直放寬（px） */
#define EW_SLIDER_START_PCT 70      /* 第一個看到的點要在軌道最左邊這麼多百分比之內 */
#define EW_SLIDER_REACH_PCT 80      /* 要拖到軌道寬度的這個百分比 */
#define EW_SLIDER_MIN_TRAVEL_PX 100 /* 從第一個看到的點起，往右至少這麼遠 */

extern const ew_shell EW_METALIO_SHELL;

/* 板子層讀電源的數字用（就是 EW_METALIO_SHELL.power） */
#define METALIO_POWER (EW_METALIO_SHELL.power)

#ifdef __cplusplus
}
#endif

#endif
