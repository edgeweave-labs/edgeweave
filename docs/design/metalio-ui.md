# Metalio UI design

The single source for the user interface of the Metalio E-Ink 4 PDA: what every page is for, how it is laid out, what the seven keys do, how the lock screen unlocks, and how the e-paper is refreshed.
Decisions (why the device is built this way) are in [SPEC-METALIO.md](../../SPEC-METALIO.md); this page holds the interface details, so they are written once.
Screen texts are shown in `code` because the device UI is in Traditional Chinese.

The pages are system apps written in Lua (`firmware/sysapps/`), so a new interface does not need new firmware. The shutdown and low-battery screens are the exception: they are drawn by C code (`firmware/ew_system/shutdown_screen.c`) because shutting down must not depend on a Lua runtime that may be broken or out of memory.

## Principles

- Plain words, no ids, no UTC, no codes on screen. Every setting has only a few big options (segmented buttons), never fine-grained values.
- One accent: black on white, with a rounded 2 px frame for cards. Colour is not available on this panel.
- Touch is for tapping targets; the three cover keys and the side keys do the paging, so a page never needs on-screen "previous" and "next" buttons except as a one-line hint that points at the key.
- On-screen text is limited to titles, data, action labels and, at most, one short line for an empty state. Reasons, caveats, recommended values and how-it-works sentences stay off the screen (owner rule, 2026-11-24); the ones worth keeping are written in [Text left off the screen](#text-left-off-the-screen) below.
- A page only draws what it has. No data means no card, never a placeholder with invented numbers.
- The system layer owns the keys that must always work (home, assistant, power) and the lock gesture; an app cannot take them.

## Screen and shared elements

- 480 x 800 pixels, portrait, 1 bit per pixel (white and black). Touch coordinates use the same space; `y` grows downwards.
- Status bar ("day bar", 38 px high, used by the home page and the all-apps page): the clock on the left (`14:05`), and on the right a bell with the unread count, the Wi-Fi mark, and the battery with its percentage. A 2 px rule closes it at `y` = 36. Tapping the bell opens the notifications page.
- Text is rasterised through `raster.text`; sizes used are 16, 20, 28 and 96 px. Small icons are 1 bit masks (`bell`, `wifi`, `gear`, `chevron_right` in `firmware/sysapps/_lib/sysui.lua`).

## Keys

| # | Key | Role | Long press |
|---|---|---|---|
| 1 | Left (cover) | Home. Always the system's; an app never sees it | Notifications |
| 2 | Middle (cover) | Previous page (on the first page of a sub-page, back one level) | Jump to the first page |
| 3 | Right (cover) | Next page (on the last page of home, opens all apps) | Keep paging, one page per second |
| 4 | Side top | Personal assistant (fixed): opens the app whose id is `assistant`; if none is installed it does nothing except write one log line, and never redraws | none |
| 5 | Volume + | Next page by default; `調音量` in the settings hands it to the foreground app as `VOL+` | none |
| 6 | Volume - | Previous page by default; handed to the app as `VOL-` with the same setting | none |
| 7 | Power | Standby; long press (3 s) shuts down. Only the power policy sees it | Shutdown |

- Keys 1, 4 and 7 belong to the system, so the user can always get home, always reach the assistant, and always shut down. Only keys 2, 3, 5 and 6 can be given to an app.
- The side top key used to force a full refresh. That is now a settings action, see [Refresh strategy](#refresh-strategy).
- A key that wakes the device from standby is swallowed (it does not reach the app that comes back); a touch that wakes it is the start of the unlock slide instead, see [Unlock by the slider](#unlock-by-the-slider).
- Only a page whose keys mean something different prints a one-line hint at the very bottom, aligned with the key it describes (home and all-apps do this for the three cover keys).

## Pages

Reference images (pixel-exact, produced by the simulator and compared byte for byte in the tests) are linked per page and listed at the end.

### Home (current, v0.2.x)

This is the home as it is built today; the owner has decided its next form, see [Home pivot](#home-pivot-next-not-implemented-yet).

Widget home: today's information, one card per widget. See [home.png](metalio-ui/v0.2.9/home.png).

- Status bar (above), then a date line at `y` = 48 in 28 px (`11月24日 星期二`).
- At the right end of the date line, the button `設定` (gear icon plus label): a 96 x 48 frame at `x` = 364, `y` = 44 that opens the settings in one tap. The touch target is 112 x 52 so a finger does not have to be exact, and it stays clear of the bell, Wi-Fi and battery above it (they end at `y` = 38) and of the widgets below it (they start at `y` = 96).
- Widgets from `y` = 96 to 760: two columns of small cards (214 x 120) or one full-width card (440 x 100), 12 px apart. A widget is the last snapshot an app published (`ui.widget`); an app that is not running still shows its last card, marked with its age after 30 minutes. A remote app that is offline is shown greyed. Widgets with no data are not drawn.
- Bottom line (`y` = 770): the page counter on the left key, `‹ 上一頁` over the middle key and `下一頁 ›` (or `全部 App ›` on the last page) over the right key.
- The status bar and the `本機` widget follow the connection at once: when Wi-Fi or the Hub connects or drops, the system sends the foreground app a `changed` event on `sys.status` (`{wifi, hub}`, only when a flag really flips), and the home page refreshes its snapshots without waiting for its one-minute timer. A flip also makes the next local-card snapshot pass run even if the last one was less than 20 seconds ago. When nothing flips, nothing is redrawn.
- Tap a widget: open its app. Tap the bell: notifications. Tap `設定`: settings. Long press on an empty place: edit home.
- Variants: [no widgets](metalio-ui/v0.2.9/home-default.png) and [remote widgets offline](metalio-ui/v0.2.9/home-offline.png).

### All apps

A grid of three columns of tiles (a mark, the name; a small tag for apps that come from the SD card or run on the host). Tap opens the app, a long press opens that app's settings (the page does not say so; if the app has no settings page, the one line `沒有設定頁` appears next to the title). Middle and right keys page; the middle key on the first page returns home. See [applist.png](metalio-ui/v0.2.10/applist.png).

### Standby (lock screen)

Shown when the device goes idle (3 minutes by default) or the power key is pressed. See [standby.png](metalio-ui/v0.2.10/standby.png).

- Date (16 px), a 96 px clock, a rule, then the same widget snapshot as the home page (the widgets that have data; nothing is invented).
- Near the bottom, the unlock slider: a rounded track 64 px high (`x` 32 to 448, `y` 668 to 732), a filled knob with a white chevron at its left end, and the text `滑動解鎖 ›` centred in the track. Below it, at the bottom right, the battery. The widgets stop above the slider.
- The page draws once. While the device sleeps (light sleep) the system reopens it every 10 minutes so the clock changes; only the part that changed is refreshed. While the USB cable is attached the page redraws itself every 10 minutes.
- It does not take touch itself: the system decides the gesture, see below.

### Notifications

Three groups: `需要決定` (a black frame, things that need a decision; the row shows the title and, when known, the time), reminders, and others, with an unread dot and the button `全部看過了`. The empty state is the single line `目前沒有通知`. Today the system posts one kind of notice (a new system version, in the others group). Left key long press opens it. See [notify.png](metalio-ui/v0.2.6/notify.png) and [notify-empty.png](metalio-ui/v0.2.10/notify-empty.png).

### Edit home

Opened by a long press on an empty place of the home page. Each card can move up or down or be removed; a list `還可以加的` shows apps that offer a widget but are not on the home page; `恢復預設` and `完成`. Five cards per page; middle and right keys page. There is no instruction line on the page. See [homeedit.png](metalio-ui/v0.2.10/homeedit.png).

### Settings

One level of menu plus sub-pages. The menu rows are `網路`, `按鍵`, `顯示`, `省電`, `通知`, `App`, `系統與更新`, each with one line of current state (data only, no explanations). A sub-page has a title with `‹` (back one level), and blocks that are laid out in order and paged when they do not fit. Every choice is a segmented button of a few big options; a change is stored and applied at once.
See [settings.png](metalio-ui/v0.2.10/settings.png).

- Keys page: a diagram of the device with the seven keys numbered, a legend that always matches the current state (key 4 reads `4 側上　個人助理`), and one choice, the volume keys (`翻頁` or `調音量`). There is no choice for the side key. [settings-keys.png](metalio-ui/v0.2.10/settings-keys.png).
- Display page: the automatic afterimage clearing (`少`, `平衡`, `多`), and the action button `清除殘影` which does one full refresh now. [settings-display.png](metalio-ui/v0.2.10/settings-display.png).
- Power page: the standby time (`1 分鐘`, `3 分鐘`, `10 分鐘`) and the battery. Nothing else is written on the page; how to wake up from standby is in [Unlock by the slider](#unlock-by-the-slider). [settings-power.png](metalio-ui/v0.2.10/settings-power.png).
- Notifications page, network page, apps list and system page: [settings-notify.png](metalio-ui/v0.2.10/settings-notify.png), [settings-net.png](metalio-ui/v0.2.10/settings-net.png), [settings-apps.png](metalio-ui/v0.2.10/settings-apps.png), [settings-sys.png](metalio-ui/v0.2.10/settings-sys.png).
- App settings: an app declares its options in `app.toml` (`choice`, `toggle`, `number`, `text`) and the system draws the page, always the same way, with the permissions at the bottom (read only; the system manages them) and `恢復預設`. [settings-app.png](metalio-ui/v0.2.10/settings-app.png) and [settings-app-about.png](metalio-ui/v0.2.10/settings-app-about.png).

### About this device

Version, boot slot, Wi-Fi and host connection, battery, number of boots. It also publishes the `本機` card of the home page. See [about.png](metalio-ui/v0.2.6/about.png).

### Shutdown

After a shutdown the panel keeps one picture, drawn by the system just before it powers off, so it always shows the current key roles. See [shutdown.png](metalio-ui/v0.2.9/shutdown.png).

- Top left: a black tag with the device name. Left: a card (`已關機`, the shutdown time, the battery at shutdown), a card of the to-dos left open (drawn only when there are any), and `按住電源鍵開機`.
- Right: four black tags aligned with the physical keys, from top to bottom: side top, volume +, volume -, power. Bottom: three tags aligned with the three cover keys. Each tag has a white icon and, above or beside it, the current role in words: `主畫面`, `上一頁`, `下一頁`, `音量+`, `音量-`, `助理` (a four-point star for the side top key), `電源`. If the volume keys are handed to apps, the labels change: [shutdown-volkeys.png](metalio-ui/v0.2.9/shutdown-volkeys.png).
- With open to-dos: [shutdown-todos.png](metalio-ui/v0.2.9/shutdown-todos.png).
- The vendor's two QR codes and brand text are not used.

### Low battery

Below 3.2 V and not charging, the device shows a full-screen notice (a battery with one cell left, `電量過低`, and the percentage `目前電量 N%`), holds it for two seconds, then shuts down with [the low-battery variant of the shutdown picture](metalio-ui/v0.2.10/shutdown-lowbatt.png) (`電量過低，已關機`, then the same action line as a normal shutdown, `按住電源鍵開機`). The notice itself: [lowbatt.png](metalio-ui/v0.2.10/lowbatt.png).

## Text left off the screen

The owner's rule (2026-11-24): do not write a pile of caveats and explanations on the device; write only where it is necessary. The device UI keeps titles, data, action labels and at most one short line for an empty state. What was removed, and what it said, so the reasons are not lost:

- Standby: `時間每 10 分鐘更新一次（墨水屏省電）`. The lock-screen clock is refreshed every 10 minutes to save e-ink power and battery.
- Home, empty state: only `還沒有小工具` stays; the sentence that apps publish widgets is gone (widgets are the last snapshot an app publishes, see Home).
- All apps: `長按一個 App 看它的設定`. A long press opens the app's settings.
- Notifications: the empty-state sentence about reminders, host news and decisions; and on a decision row `還不能在這裡選，請到手機或主機上決定`. Decisions cannot be answered on the device yet; they are answered on the phone or the host.
- Edit home: the header line about how to open the page and what the buttons do, `點「完成」離開`, and `（中鍵、右鍵翻頁）`. A long press on an empty place opens the page, the card buttons move or remove a widget, widgets come from apps, and the middle and right keys page.
- Settings menu footer: that every item has only a few big options, and that updates are pushed by the host and a new version that does not start rolls back by itself. The menu rows also lost `4G、借網路 還沒開放`, `側上鍵：個人助理` and `其他：只列出`.
- Settings, network: the order Wi-Fi, 4G, borrowed network (tried in that order, switched automatically); that a new network's password is typed in the phone assistant or on the host; that borrowing a network goes over Bluetooth to the host or the phone, is slow and only enough for text data.
- Settings, keys: `只有 2、3、5、6 能給 App 換頁。左鍵、側上鍵和電源鍵永遠是系統的…`. Only keys 2, 3, 5 and 6 can be given to an app; the left, side top and power keys always belong to the system (the left key always gets home, the side top key opens the assistant and does nothing if none is installed). The legend entry for key 4 also lost `（預留）`.
- Settings, display: `電子紙畫面用久了會留下淡淡的殘影。`, `清除得越多，畫面越乾淨，但更常整頁閃一下、也比較耗電。「平衡」是建議值。` and the section `現在就清 · 整頁刷新一次`. Afterimages build up on e-paper; clearing more often keeps the panel cleaner but flashes more and costs power; `平衡` is the recommended value. The `清除殘影` button does one full refresh.
- Settings, power: the sentences that the device goes to standby after the idle time, keeps the last page, and wakes by sliding the slider or pressing any key with the previous screen intact.
- Settings, notifications: that only decisions vibrate and the rest only list in the notification centre, `其他通知 只列出`, and that the notification sources are not connected yet.
- Settings, apps: the legend `內建 = 系統帶的 · 遠端 = 在主機上跑。點一個 App 看它的設定。` (built in means shipped with the system, remote means running on the host).
- Settings, app page: the sub-labels `App 宣告的` (options) and `系統管，App 改不了` (permissions are managed by the system), the hint `在主機或手機上改` under a read-only text value (the device has no keyboard), and the long sentences for an app with no settings page or no options (now `沒有設定頁`, `沒有可以調的選項`).
- Settings, system: `（含這一次）` after the boot count, `時鐘還沒校準，算不出來` (now `時鐘未校準`), and the footer about updates.
- Low battery notice: `即將關機，請充電`. Low battery shutdown picture: `請先充電，再按住電源鍵開機` (now the same `按住電源鍵開機` as a normal shutdown).

## Home pivot (next, not implemented yet)

Status: **design decided by the owner on 2026-11-24; nothing of this is built.** Today's home (above, "Home (current, v0.2.x)") stays as it is until a separate implementation task replaces it. The reference images for this layout will be added when it is implemented.

The home becomes a three-panel pivot, in the style of Windows Phone: notifications, widgets and the app list sit side by side and the user moves between them.

```
+--------------------------------------+
| 14:05                  (bell) wifi 55%|   shared status bar
+--------------------------------------+
|  通知     [ 首頁 ]     App          |   pivot header: the current title is bold and large
+--------------------------------------+
|                                      |
|   (the content of the current panel) |
|                                      |
|   首頁:  widgets, `設定` at top right |
|   通知:  the notification list        |
|   App:   the grid of all apps         |
|                                      |
+--------------------------------------+
|               o  (*)  o              |   page dots: 通知 | 首頁 | App
+--------------------------------------+
```

- **Panels.** Three panels in a fixed order, with no wrap-around: `通知` (the notification list), `首頁` (the widgets) and `App` (all apps). The device boots into the centre panel, `首頁`. The left key (home) always returns to the centre panel.
- **Header.** The shared status bar stays on top. Below it a pivot header shows the three titles; the current one is bold and large, the others lighter. Tapping a title jumps to that panel. A page-dot indicator at the bottom shows where you are (`○ ● ○`).
- **Navigation.** A horizontal swipe of at least about 100 px that is horizontal-dominant (`|dx| > 2 * |dy|`) moves one panel; swiping left goes to the panel on the right. There is no swipe animation: each switch is one partial refresh of the panel, about 0.65 s on the e-ink screen.
- **Overflow.** When a panel has more content than fits on one screen, a vertical swipe or the middle and right keys page within the panel. The right key on the last page of a panel moves to the next panel.
- **Per panel.**
  - The bell in the status bar jumps to the `通知` panel.
  - The `設定` button stays at the top right of the `首頁` panel.
  - On the `App` panel a long press on an app opens that app's settings, as today.
- **Standby.** Standby recognises only the unlock slider (see [Unlock by the slider](#unlock-by-the-slider)), so the slider never conflicts with the pivot swipe: the pivot swipe is only read on the home panels, never on the lock screen.

## Unlock by the slider

The standby page used to unlock on any touch, which unlocked the device by accident; then on a swipe up. Now it shows a visible slider and only dragging its knob from left to right unlocks it, which is more intuitive. The rule is a small pure function, `ew_swipe` (`firmware/ew_system/ew_swipe.c`, the file name is kept), tested in `tests/test_ew_swipe.py`.

The gesture is judged in C, so the slider rectangle is a set of fixed constants in `firmware/ew_system/ew_swipe.h` (`EW_SLIDER_X`, `EW_SLIDER_Y`, `EW_SLIDER_W`, `EW_SLIDER_H`) and the standby app draws the track at the same numbers (the `SLIDER` table at the top of `firmware/sysapps/standby/main.lua`); a test compares the two. A system call that registers the rectangle would add a new contract method and a state that can go stale, for a slider that only exists on this page and never moves.

| Constant | Value | Meaning |
|---|---|---|
| `EW_SLIDER_X`, `EW_SLIDER_Y`, `EW_SLIDER_W`, `EW_SLIDER_H` | 32, 668, 416, 64 | The track, just above the battery line |
| `EW_SLIDER_MARGIN` | 24 px | The start point may be this far above or below the track (a finger does not have to be exact) |
| `EW_SLIDER_START_PCT` | 40 | The start point must be in the left 40 percent of the track (where the knob is) |
| `EW_SLIDER_REACH_PCT` | 80 | The finger must reach 80 percent of the track width |
| `ew_swipe_dominance` | 2 | Horizontal movement must dominate: `|dx| > 2 * |dy|` |

- The start of a contact is the first point the system sees, whether a `down` or a `move`. When a touch also wakes the chip from light sleep, the first `down` can be lost; the first `move` is then the start, so the drag that woke the device counts. A contact whose start is outside the start area never unlocks, however it moves afterwards.
- It unlocks on the `move` that crosses the threshold (the finger does not have to lift); a single big jump is judged on `up`. One contact unlocks once. There is no knob animation and no intermediate refresh: an e-paper refresh is expensive, so the screen changes once, when the device unlocks.
- Taps, short drags, drags elsewhere, drags that start right of 40 percent, right-to-left drags and vertical or diagonal drags are swallowed: nothing happens and nothing is redrawn.
- The rest of the contact that unlocked is swallowed too, so it never reaches the app that comes back.
- Physical keys still unlock with any key, as before. The power key unlocks too.
- Whatever was in the foreground before standby comes back, including a remote app (`~remote`).
- Firmware wiring (so the slide is seen): a wake caused only by touch does not leave standby in the power loop, and the board layer does not swallow that touch. The power loop leaves standby only when the system layer has (`ew_system_in_standby`), so an ignored touch lets the device go back to sleep once 15 seconds have passed since the last touch (`EW_POWER_USER_GRACE_MS`).
- The track corners use the contract's largest rectangle radius (8), so the track is a rounded rectangle rather than a pill.

## Refresh strategy

The panel is an SSD1677 e-paper, 800 x 480. A partial refresh takes about 0.56 s regardless of the area, a full refresh about 1 s and it flashes. The values live in `boards/metalio-e-ink4.toml` and the decision is one shared function (`node_refresh_decide`), so the simulator and the device behave the same.

- Pages refresh partially: only the rectangle that changed is sent, and a page turn (about 80 percent of the screen) is still partial. Nothing is sent when the picture did not change, so a swallowed touch, a refused tap or an unchanged clock costs nothing.
- Afterimage control is automatic: after `partial_max` partial refreshes in a row the next one is a fast full refresh (`FULL_FAST`). The setting `殘影清除` maps `少`, `平衡`, `多` to 8, 4 and 2. The accumulated changed area is also capped at 250 percent of the screen, and a refresh more than 30 minutes after the last full one is a normal full refresh.
- Manual clearing is an action, not a key: the `清除殘影` button on the display page asks the system for one normal full refresh (`FULL`) of the page on screen. It does not change the automatic setting.
- Standby and shutdown pages are full refreshes by nature. The standby clock changes by a partial refresh of its own area every 10 minutes.
- Home refreshes only the cards whose snapshot changed. Apps are not kept running in the background to update widgets; the system reads the last snapshot and, for a short moment before the home page opens, lets the local card app run quietly to publish its numbers.

## Reference images

All pages above, by the folder of the release that last changed them. The tests compare the simulator output with these images pixel for pixel; after a change, regenerate with `EW_UPDATE_REFS=1` on `tests/test_sys_home.py`, `tests/test_settings_screens.py`, `tests/test_shutdown_screen.py` and `tests/test_sysapps_host.py`, then look at every changed picture before committing.

| Folder | Pictures |
|---|---|
| `metalio-ui/v0.2.10/` | [standby](metalio-ui/v0.2.10/standby.png) (the unlock slider), [applist](metalio-ui/v0.2.10/applist.png), [homeedit](metalio-ui/v0.2.10/homeedit.png), [notify-empty](metalio-ui/v0.2.10/notify-empty.png), [settings](metalio-ui/v0.2.10/settings.png), [settings-net](metalio-ui/v0.2.10/settings-net.png), [settings-keys](metalio-ui/v0.2.10/settings-keys.png), [settings-display](metalio-ui/v0.2.10/settings-display.png), [settings-power](metalio-ui/v0.2.10/settings-power.png), [settings-notify](metalio-ui/v0.2.10/settings-notify.png), [settings-apps](metalio-ui/v0.2.10/settings-apps.png), [settings-sys](metalio-ui/v0.2.10/settings-sys.png), [settings-app](metalio-ui/v0.2.10/settings-app.png), [settings-app-about](metalio-ui/v0.2.10/settings-app-about.png), [lowbatt](metalio-ui/v0.2.10/lowbatt.png), [shutdown-lowbatt](metalio-ui/v0.2.10/shutdown-lowbatt.png) |
| `metalio-ui/v0.2.9/` | [home](metalio-ui/v0.2.9/home.png), [home-default](metalio-ui/v0.2.9/home-default.png), [home-offline](metalio-ui/v0.2.9/home-offline.png), [shutdown](metalio-ui/v0.2.9/shutdown.png), [shutdown-volkeys](metalio-ui/v0.2.9/shutdown-volkeys.png), [shutdown-todos](metalio-ui/v0.2.9/shutdown-todos.png) |
| `metalio-ui/v0.2.8/` | Shutdown and low-battery pictures before the side top key became the assistant |
| `metalio-ui/v0.2.7/` | Settings pages (network, notifications, apps, system, app settings); the older versions of the settings, keys, display and power pages |
| `metalio-ui/v0.2.6/` | [notify](metalio-ui/v0.2.6/notify.png), [about](metalio-ui/v0.2.6/about.png); the older home and standby pictures |
| `metalio-ui/v0.2.5/` | The first home and about pictures |
