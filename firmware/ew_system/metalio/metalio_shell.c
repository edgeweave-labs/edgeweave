/* Metalio E-Ink 4 的 shell 資料：見 metalio_shell.h。 */
#include "metalio_shell.h"

const ew_shell EW_METALIO_SHELL = {
    .keys = {
        .nkeys = EW_PKEY_COUNT,
        /* 預設（SPEC-METALIO §11-4）：左＝首頁；中＝上一頁；右＝下一頁；音量＋／－＝下一頁／上一頁；側上＝個人助理（固定，沒有設定項）。 */
        .role_default = {
            [EW_PKEY_LEFT] = EW_ROLE_HOME,
            [EW_PKEY_MIDDLE] = EW_ROLE_PREV,
            [EW_PKEY_RIGHT] = EW_ROLE_NEXT,
            [EW_PKEY_VOL_UP] = EW_ROLE_NEXT,
            [EW_PKEY_VOL_DOWN] = EW_ROLE_PREV,
            [EW_PKEY_SIDE] = EW_ROLE_ASSISTANT,
        },
        /* 音量鍵當自己的鍵（app 綁得到 VOL+／VOL-），不再翻頁；其餘照預設 */
        .role_vol_own = {
            [EW_PKEY_LEFT] = EW_ROLE_HOME,
            [EW_PKEY_MIDDLE] = EW_ROLE_PREV,
            [EW_PKEY_RIGHT] = EW_ROLE_NEXT,
            [EW_PKEY_VOL_UP] = EW_ROLE_VOL_UP,
            [EW_PKEY_VOL_DOWN] = EW_ROLE_VOL_DOWN,
            [EW_PKEY_SIDE] = EW_ROLE_ASSISTANT,
        },
        .home_pkey = EW_PKEY_LEFT,          /* 左鍵永遠屬於系統，對照表改不了 */
        .home_name = "左鍵",
        .assistant_pkey = EW_PKEY_SIDE,     /* 側上鍵固定是個人助理（kv 裡舊的 side 設定直接忽略） */
        .soft_pkey = {EW_PKEY_MIDDLE, EW_PKEY_RIGHT},   /* 軟鍵 2＝中鍵、3＝右鍵 */
        .soft_x = {240, 400},                           /* 標籤的中心對著實體鍵 */
        .rescue_pkey = EW_PKEY_VOL_DOWN,    /* 救援組合鍵：開機後 5 秒內按下音量－、按住 5 秒 */
        .rescue_window_ms = 5000u,
        .rescue_hold_ms = 5000u,
    },
    .lock = {
        .date = {.x = 32, .y = 36, .px = 16},
        .time = {.x = 28, .y = 62, .px = 96},
        .sync = {.x = 448, .y = 36, .px = 16},    /* 靠右對齊，右邊留 32，和日期的左邊一樣 */
        .slider = {
            .x = EW_SLIDER_X,
            .y = EW_SLIDER_Y,
            .w = EW_SLIDER_W,
            .h = EW_SLIDER_H,
            .margin = EW_SLIDER_MARGIN,
            .start_pct = EW_SLIDER_START_PCT,
            .reach_pct = EW_SLIDER_REACH_PCT,
            .min_travel_px = EW_SLIDER_MIN_TRAVEL_PX,
        },
    },
    .power = {
        .standby_min_default = 3u,          /* 待機分鐘的預設（系統設定之後可選 1／3／10） */
        .standby_min_max = 120u,            /* 超過就夾住（輸入來自設定值，不信任） */
        /* 同步週期（系統設定「省電 › 同步」的選項編號＝EW_SYNC_*）：即時 0（連線一直開著，沒有同步窗口）、每 15 分鐘、每小時（也是一次 light sleep 最久能睡的時間，board::light_sleep 夾在一小時） */
        .sync_period_ms = {[EW_SYNC_LIVE] = 0u, [EW_SYNC_15MIN] = 900000u, [EW_SYNC_HOURLY] = 3600000u},
        .sync_slack_ms = 30000u,
        .tick_margin_ms = 30u,
        .sync_cap_ms = 20000u,              /* Wi-Fi 重連（約 3–5 秒）＋連 Hub、宣告、收完排隊的東西 */
        .touch_idle_ms = 4000u,             /* 一次拖動解鎖用不到這麼久，輕點、短拖、碰一下就放的，4 秒後回去睡（舊版 15 秒） */
        .boot_lock_ms = 15000u,             /* 開機、畫待機頁要幾秒，使用者要看得到滑桿 */
        .deep_batt_pct = 15u,               /* 電量低於 15%（沒在充電）才深睡：分針時鐘會把剩下的電耗光 */
        .deep_idle_ms = 28800000u,          /* ……或鎖定滿 8 小時（桌上的一個晚上）：沒人在看時鐘。原廠沒有深睡（待機 30 分鐘直接關機），偏差見 SOURCE.md 41 */
        .ota_min_batt_pct = 30u,            /* 推來的 OTA 只在電量高於 30% 或插著電才收 */
        /* 低電量關機照原廠 battery_uv_shutdown.cc:21-24,86-104（括號是原廠常數名） */
        .batt_shutdown_mv = 3200u,          /* kShutdownThresholdMv */
        .batt_valid_min_mv = 2500u,         /* kValidVbatMinMv */
        .batt_charging_ma = 5,              /* kChargingCurrentMa */
        .batt_notice_ms = 2000u,            /* kWarningHoldMs */
        .batt_check_ms = 1000u,             /* 原廠每秒檢查一次（esp_timer 的 1 秒評估計時器） */
        /* 滿頻（Full／NetActive／StandbyUi）＝原廠 CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ＝240；只有關 Wi-Fi 的空閒（原廠 AppIdle，NormalizeIdleMhz；原廠預設 240）用設定值 */
        .cpu_mhz_full = 240,
        .cpu_mhz_idle_default = 240,
    },
    .title_default = "PDA",
};
