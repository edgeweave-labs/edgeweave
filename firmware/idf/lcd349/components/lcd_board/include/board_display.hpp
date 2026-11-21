#pragma once
// 3.49 觸控 LCD 的面板：AXS15231B，QSPI，驅動走 Component Manager 的 espressif/esp_lcd_axs15231b。
// EdgeWeave 的場景是 640×172 的橫條；面板原生是 172×640，這裡轉 90 度推出去（ROTATION 方向 B 段用讀回的畫面確認）。
// 螢幕亮滅（契約 display.backlight 的 off／idle／state）：亮＝DISPON＋BL_EN，滅＝先關 BL_EN 再 DISPOFF（見 board_backlight.hpp）。
// 螢幕只有被碰、按 BOOT、開機時才會亮；present 不會把關著的螢幕點亮（關屏期間 app 照常送畫面，面板記憶體照樣更新）。
// 閒置關屏：display_mark_activity 在螢幕亮起與每次讀到觸控時更新（present 不算）；display_idle_check 超過 display_set_idle 設的秒數
// （預設 60；0＝不自動關）沒動靜就關。亮滅的每一次變化記成一則待發布的 state（display_state_poll 取走），node_core 把它發布出去。
// 「關屏後第一下只喚醒」：螢幕關著時 display_is_on() 是 false，呼叫端（app_main）讀它決定這次接觸要不要吃掉（touch_swallow_contact）。
// 面板重置與背光都走 TCA9554（board_expander.hpp），display_init 需要 i2c_init()＋expander_init() 已成功。
#include <cstddef>
#include <cstdint>

namespace board {

inline constexpr int kSceneW = 640;
inline constexpr int kSceneH = 172;
inline constexpr int kPanelW = 172;
inline constexpr int kPanelH = 640;
// 觸控轉場景座標的選擇（0＝col→x 直接對應，1＝反向）。B 段點了看反白位置對不對，不對就換。
inline constexpr int kRotation = 0;
// 閒置多久關螢幕（毫秒）的預設值（契約 display.backlight.idle：沒設過是 60 秒）。桌上 USB 供電，關背光＋顯示就好，不深睡、不斷 Hub。
inline constexpr uint32_t kIdleTimeoutMs = 60000;

// 螢幕為什麼亮或滅。順序和契約的 ScreenWhy 一樣（tests/test_backlight_contract.py 核對），app_main 直接轉成整數交給 node_core。
enum class ScreenWhy : int { Touch = 0, Button = 1, Idle = 2, Off = 3, Boot = 4, App = 5 };

// 面板起來、清成黑。lit＝true：接著點亮（原因 why），test_pattern 為真再跑 3 秒開機測試圖；
// lit＝false（電池上的定時喚醒，沒有人在看）：背光不開、面板 DISPOFF，只留一則「滅（why）」的待發布 state 讓 app 知道螢幕是暗的。
bool display_init(bool lit, ScreenWhy why, bool test_pattern);
void display_on(ScreenWhy why);
void display_off(ScreenWhy why);
bool display_is_on();
// 閒置關屏的秒數（0＝不自動關）；不寫進 RTC，重開機回到預設 60（要 app 再送一次）。
void display_set_idle(uint32_t seconds);
// 有一則亮滅的變化還沒被取走就回 true 並填值、清掉它；沒有回 false。連線斷著時發生的變化會留著（只留最新的一則）。
bool display_state_poll(bool *on, ScreenWhy *why);
// 螢幕關了多久（毫秒）；亮著回 -1。有線待命的 USB 診斷用（見 app_main.cpp 的 usb_note_*）。
int32_t display_off_age_ms(uint32_t now_ms);
// indexed framebuffer（palette 索引，每像素 1 byte，640×172）→ 轉向＋RGB565 → 推上屏。失敗回 false。
bool display_present_indexed(const uint8_t *fb, int w, int h, const char *const *palette, int palette_count);
void display_mark_activity();
void display_idle_check(uint32_t now_ms);

}  // namespace board
