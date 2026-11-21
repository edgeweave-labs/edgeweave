#pragma once
// 電池模式的醒來規則（純函式，沒有 IDF 依賴；tests/test_battery_mode.py 用 gcc 編來驗）。
//
// 一、這次開機是怎麼來的、螢幕該不該亮（ew_boot_plan_for）：
//   - 冷開機、軟重開（沒有深睡喚醒原因）：節點醒來原因 first_boot；螢幕亮（why＝boot）。開機測試圖（R/G/B/W，停 3 秒、閃色）只在
//     「晶片剛上電」（重開原因 power_on）時跑：它是接線的驗證，不該出現在 OTA 重開、當機重開、深睡或觸控喚醒裡（2026-11-21 真機回報閃爍）。
//   - 定時喚醒（timer）：螢幕不亮。電池上每 5 分鐘醒來問一次 Hub，沒有人在看就不要亮背光；
//     只留一則「滅（idle）」的待發布 state，讓 app 知道螢幕是暗的（深睡前的亮滅 state 在 RAM 裡，睡一覺就沒了）。
//   - BOOT 鍵喚醒：螢幕亮（why＝button）；觸控喚醒（觸控 INT 經 TCA9554 到 EXIO_INT）：螢幕亮（why＝touch），
//     叫醒的那次接觸整段吃掉（「關屏後第一下只喚醒」）。BOOT 在 node_core 眼裡是 button（會發一組 BOOT 的 down／up／click 事件）；
//     觸控不是按鍵，醒來原因記 other（契約 WakeReason 沒有 touch，也不該憑空發 BOOT 事件給 app）。
//     觸控喚醒要先確認是真的碰到（ew_touch_early、ew_touch_confirmed）才亮：TCA9554 的 INT 對 IMU、RTC 的中斷腳也會動，
//     雜訊喚醒不能亮背光、不能 hold 一整輪；確認不了就不亮、不連線，直接睡回去（算進雜訊連續次數）。
//   - esp_sleep_get_wakeup_cause() 在軟重開之後還會留著上一次深睡的原因（暫存器沒清），所以只有「重開原因是深睡喚醒」時才採信；
//     否則先前是 timer 的話，之後 OTA 重開機的那次開機會被誤報成 timer。
// 二、睡前要不要把觸控／擴充器中斷當喚醒源（ew_exio_arm、ew_touch_spurious_next）：
//   TCA9554 的 INT 要讀過輸入暫存器才放開；沒放開就設成 ext1 喚醒源，板子會一睡下去就被叫醒（開關機循環把電池耗光，電子紙踩過同一種坑）。
//   所以睡前讀暫存器（有限次）、確認 GPIO8 回高才設；放不開就只靠 BOOT 和定時。另外 TCA9554 的 INT 對所有輸入腳（IMU、RTC 的中斷）都會動，
//   連續幾次「觸控喚醒卻整段沒有真的觸控」就當成雜訊，下一次睡不設觸控喚醒源（之後一次定時或 BOOT 喚醒就恢復）。
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* esp_sleep_wakeup_cause_t 的對照（呼叫端轉成這幾個整數，這個檔不含 esp_sleep.h） */
enum { EW_CAUSE_UNDEFINED = 0, EW_CAUSE_TIMER = 1, EW_CAUSE_EXT1 = 2, EW_CAUSE_GPIO = 3, EW_CAUSE_OTHER = 4 };

/* 節點醒來原因：數字和 node_core.h 的 NODE_WAKE_* 相同（app_main 用 static_assert 核對） */
enum { EW_NW_FIRST_BOOT = 0, EW_NW_TIMER = 1, EW_NW_BUTTON = 2, EW_NW_OTHER = 3 };

/* 螢幕為什麼亮或滅：數字和 board_display.hpp 的 ScreenWhy（契約的 ScreenWhy）相同（tests 核對） */
enum { EW_WHY_TOUCH = 0, EW_WHY_BUTTON = 1, EW_WHY_IDLE = 2, EW_WHY_OFF = 3, EW_WHY_BOOT = 4, EW_WHY_APP = 5 };

#define EW_BOOT_GPIO 0   /* BOOT 鍵（board_buttons.cpp） */
#define EW_EXIO_INT_GPIO 8 /* TCA9554 的中斷腳（boards toml：pins.expander.int_gpio；V2 的 EXIO_INT） */

typedef struct {
    int node_wake;         /* EW_NW_* */
    int screen_on;         /* 1＝這次開機點亮螢幕 */
    int why;               /* EW_WHY_*：點亮的原因；螢幕不亮時是留給 app 的那則「滅」的原因 */
    int test_pattern;      /* 1＝跑開機測試圖（只有冷開機／軟重開） */
    int swallow_contact;   /* 1＝叫醒的那次接觸要整段吃掉（觸控喚醒） */
    int touch_wake;        /* 1＝這次是觸控喚醒：先暗著開機，確認真的碰到（ew_touch_confirmed）才亮（screen_on／why 是確認之後的樣子）*/
} ew_boot_plan;

/* cause：EW_CAUSE_*；from_deep_sleep：重開原因是不是深睡喚醒（esp_reset_reason()＝ESP_RST_DEEPSLEEP）；
 * power_on：重開原因是晶片剛上電（esp_reset_reason()＝ESP_RST_POWERON），只有它才跑開機測試圖；
 * ext1_mask：喚醒的 GPIO 位元（esp_sleep_get_ext1_wakeup_status()，bit n＝GPIOn）。 */
static inline ew_boot_plan ew_boot_plan_for(int cause, int from_deep_sleep, int power_on, uint64_t ext1_mask)
{
    ew_boot_plan p;

    p.node_wake = EW_NW_FIRST_BOOT;
    p.screen_on = 1;
    p.why = EW_WHY_BOOT;
    p.test_pattern = power_on ? 1 : 0;
    p.swallow_contact = 0;
    p.touch_wake = 0;
    if (!from_deep_sleep) {
        return p;                        /* 沒有深睡喚醒：留著的 cause 是上一次的，不採信 */
    }
    switch (cause) {
    case EW_CAUSE_TIMER:
        p.node_wake = EW_NW_TIMER;
        p.screen_on = 0;
        p.why = EW_WHY_IDLE;
        p.test_pattern = 0;
        break;
    case EW_CAUSE_EXT1:
        p.test_pattern = 0;
        p.node_wake = EW_NW_BUTTON;
        if ((ext1_mask & (1ULL << EW_BOOT_GPIO)) != 0u) {
            p.why = EW_WHY_BUTTON;       /* BOOT 優先：兩個同時到就當按鍵 */
        } else if ((ext1_mask & (1ULL << EW_EXIO_INT_GPIO)) != 0u) {
            p.node_wake = EW_NW_OTHER;
            p.why = EW_WHY_TOUCH;
            p.swallow_contact = 1;
            p.touch_wake = 1;
        } else {
            p.node_wake = EW_NW_OTHER;   /* 認不得是哪一腳：當成不明原因，螢幕照亮（有人叫醒總比暗著好） */
            p.why = EW_WHY_BOOT;
        }
        break;
    case EW_CAUSE_GPIO:
        p.test_pattern = 0;
        p.node_wake = EW_NW_BUTTON;
        p.why = EW_WHY_BUTTON;
        break;
    default:
        p.node_wake = EW_NW_OTHER;
        p.test_pattern = 0;
        break;
    }
    return p;
}

#define EW_TOUCH_CONFIRM_MS 1000       /* 觸控喚醒開機後，最多等多久看有沒有真的接觸 */
#define EW_TOUCH_INT_BIT 0u            /* TCA9554 輸入暫存器裡觸控 INT 的位元（EXIO0，低電位有效） */

/* 擴充器輸入暫存器在開機最早的時候就讀一次（比顯示初始化早，約喚醒後 0.2 秒；不用等 1 秒以上的初始化）：
 * 觸控 INT 這一刻還在低（手指還壓著、晶片還在報點），或和睡前的基準值不同（baseline_valid 才比），就是「碰到」的證據。
 * TCA9554 沒有鎖存：INT 腳在輸入回到原狀時會自己放開，所以手指早就放開的快速輕點在硬體上留不下記號——那種只能靠接下來 1 秒內
 * 晶片有沒有回報接觸（ew_touch_confirmed 的第二個引數）；兩個都沒有就當雜訊。 */
static inline int ew_touch_early(uint32_t bits, uint32_t baseline, int baseline_valid)
{
    if (((bits >> EW_TOUCH_INT_BIT) & 1u) == 0u) {
        return 1;
    }
    return baseline_valid && (((bits ^ baseline) >> EW_TOUCH_INT_BIT) & 1u) != 0u;
}

/* 觸控喚醒是不是真的：開機最早的擴充器讀值有證據，或開機後 EW_TOUCH_CONFIRM_MS 內晶片回報過接觸。 */
static inline int ew_touch_confirmed(int early_evidence, int contact_in_window)
{
    return early_evidence || contact_in_window;
}

#define EW_EXIO_CLEAR_TRIES 5          /* 睡前最多讀幾次擴充器輸入暫存器想把 INT 放開 */
#define EW_TOUCH_SPURIOUS_MAX 5        /* 連續幾次「觸控喚醒卻沒有真的觸控」之後，下一次睡不設觸控喚醒源 */

/* 睡前要不要把 EXIO_INT 設成喚醒源：擴充器可用、INT 已經放開（回高）、而且最近沒有連續的雜訊喚醒。 */
static inline int ew_exio_arm(int expander_ok, int int_released, unsigned spurious_streak)
{
    return expander_ok && int_released && spurious_streak < EW_TOUCH_SPURIOUS_MAX;
}

/* 這次開機結束（要睡了）時更新雜訊連續次數：觸控喚醒而且整段沒有真的觸控＝雜訊（加一）；真的碰到、或不是觸控喚醒＝歸零。 */
static inline unsigned ew_touch_spurious_next(unsigned streak, int woke_by_touch, int touch_seen)
{
    if (woke_by_touch && !touch_seen) {
        return streak < 255u ? streak + 1u : streak;
    }
    return 0u;
}

#ifdef __cplusplus
}
#endif
