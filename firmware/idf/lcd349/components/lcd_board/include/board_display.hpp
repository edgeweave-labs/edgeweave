#pragma once
// 3.49 觸控 LCD 的面板：AXS15231B，QSPI，驅動走 Component Manager 的 espressif/esp_lcd_axs15231b。
// EdgeWeave 的場景是 640×172 的橫條；面板原生是 172×640，這裡轉 90 度推出去（ROTATION 方向 B 段用讀回的畫面確認）。
// 閒置關螢幕：display_mark_activity 在每次 present／讀到觸控時更新；display_idle_check 超過
// IDLE_TIMEOUT_MS 沒動靜就關背光（BL_EN）再 DISPOFF；下次 present 或喚醒再 DISPON＋開背光（見 board_backlight.hpp）。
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
// 閒置多久關螢幕（毫秒）。桌上 USB 供電，關背光＋顯示就好，不深睡、不斷 Hub。
inline constexpr uint32_t kIdleTimeoutMs = 120000;

bool display_init();
void display_on();
void display_off();
bool display_is_on();
// 螢幕關了多久（毫秒）；亮著回 -1。有線待命的 USB 診斷用（見 app_main.cpp 的 usb_note_*）。
int32_t display_off_age_ms(uint32_t now_ms);
// indexed framebuffer（palette 索引，每像素 1 byte，640×172）→ 轉向＋RGB565 → 推上屏。失敗回 false。
bool display_present_indexed(const uint8_t *fb, int w, int h, const char *const *palette, int palette_count);
void display_mark_activity();
void display_idle_check(uint32_t now_ms);

}  // namespace board
