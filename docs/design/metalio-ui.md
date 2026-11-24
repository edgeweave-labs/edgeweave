# Metalio UI design

The single source for the user interface of the Metalio E-Ink 4 PDA: what every page is for, how it is laid out, what the seven keys do, how the lock screen unlocks, and how the e-paper is refreshed.
Decisions (why the device is built this way) are in [SPEC-METALIO.md](../../SPEC-METALIO.md); this page holds the interface details, so they are written once.
The overall direction (visual language, copy rule, structure, icons) and which screens of the owner's design canvas exist on the device are in [metalio-design-direction.md](metalio-design-direction.md); UI work follows that page and this one.
Screen texts are shown in `code` because the device UI is in Traditional Chinese.

The pages are system apps written in Lua (`firmware/sysapps/`), so a new interface does not need new firmware. The shutdown and low-battery screens are the exception: they are drawn by C code (`firmware/ew_system/metalio/shutdown_screen.c`) because shutting down must not depend on a Lua runtime that may be broken or out of memory.

## Principles

- Plain words, no ids, no UTC, no codes on screen. Every setting has only a few big options (segmented buttons), never fine-grained values.
- One accent: black on white, with a rounded 2 px frame for cards. Colour is not available on this panel.
- Touch is for tapping targets and swiping; the two grey cover keys and the volume keys do the paging, so a page never needs on-screen "previous" and "next" buttons. Only an app that gives a key its own function prints that function, right above the key (see [Soft keys](#soft-keys)).
- On-screen text is limited to titles, data, action labels and, at most, one short line for an empty state. Reasons, caveats, recommended values and how-it-works sentences stay off the screen (owner rule, 2026-11-24); the ones worth keeping are written in [Text left off the screen](#text-left-off-the-screen) below.
- A page only draws what it has. No data means no card, never a placeholder with invented numbers.
- The system layer owns the keys that must always work (home, assistant, power) and the lock gesture; an app cannot take them.

## Screen and shared elements

- 480 x 800 pixels, portrait, 1 bit per pixel (white and black). Touch coordinates use the same space; `y` grows downwards.
- **Chrome (owned by the system).** The status bar and the app title row are drawn by the system on top of every foreground app (`firmware/ew_system/chrome.c`, the capability `ui.chrome`); no app draws them and no app can cover them (the system wipes the area and draws it again on every `show`). An app chooses `full`, `bare` or `fullscreen` (`[ui] chrome` in `app.toml`, or `chrome:set`) and is told its usable rectangle.

  | Mode | Drawn by the system | Usable rect starts at `y` |
  |---|---|---|
  | `full` (default) | status bar, title row | 98 |
  | `bare` | status bar | 38 |
  | `fullscreen` | nothing (lock screen, readers) | 0 |

  Status bar (38 px high): the clock on the left (`14:05`; nothing while the clock was never set), and on the right, from the right edge: the battery percentage and icon, the network (a Wi-Fi mark, struck through when there is no link; `4G` for a cellular link), and a bell with the unread count. A 2 px rule closes it at `y` = 36. The bar redraws by itself at every minute and when the unread count, the network or the battery changed; a refresh only happens when something in it is different. Title row (`full`, `y` = 38 to 97): the app name or the title the app set at 28 px, `‹` at the left when the app asked for a back arrow, a gear at the right when the app declares settings (it opens that app's settings page), and a 2 px rule at `y` = 96. A touch that starts in the chrome never reaches the app. Tapping the bell goes to the `通知` panel of the home page, unless the app subscribed to the `bell` event (the home page does, to switch panels in place).
- Text is rasterised through `raster.text`; sizes used are 16, 20, 28 and 96 px. Small icons are 1 bit masks (`bell`, `wifi`, `gear`, `chevron_right`, page dots) in the UI kit `runtime/lua/ui.lua` (`weave.ui`, one copy for every app, system apps included). The system draws the status bar icons in C with the same art.

## Keys

The device has seven keys. The bottom bezel has three touch keys below the panel: key 1 (x = 80) is an orange round button, key 2 (the middle pill, x = 400) and key 3 (the right pill, x = 240) are grey pills; the touch controller reports the three keys at fixed coordinates (y = 900), so the x values are not geometric positions. The right edge has, from top to bottom, the side key (4), the volume rocker (5 +, 6 -) and the power key (7). The positions are in `boards/metalio-e-ink4.toml` (`[pins.vkeys]`), the side key sizes follow the shutdown picture.

| # | Key | Role | Long press |
|---|---|---|---|
| 1 | Bottom left, orange round | Home: always returns to the `首頁` panel. Always the system's; an app never sees it | The `通知` panel |
| 2 | Bottom middle, grey pill | Previous page (global); an app can give it a label and its own function ([Soft keys](#soft-keys)) | none (the app may define one) |
| 3 | Bottom right, grey pill | Next page (global); an app can give it a label and its own function | none (the app may define one) |
| 4 | Side top | Personal assistant (fixed): opens the app whose id is `assistant`; if none is installed it does nothing except write one log line, and never redraws | none |
| 5 | Volume + | Next page by default; `調音量` in the settings hands it to the foreground app as `VOL+` | none |
| 6 | Volume - | Previous page by default; handed to the app as `VOL-` with the same setting | none |
| 7 | Power | Standby; long press (3 s) shuts down. Only the power policy sees it. While locked, a short press unlocks | Shutdown (also while locked) |

- Keys 1, 4 and 7 belong to the system, so the user can always get home, always reach the assistant, and always shut down. Only keys 2, 3, 5 and 6 can be given to an app.
- The only global functions of keys 2 and 3 are previous page and next page. The old system-level long-press extras (`jump to the first page`, `keep paging, one page per second`) are gone: detailed operations belong to the apps.
- The side top key used to force a full refresh. That is now a settings action, see [Refresh strategy](#refresh-strategy).
- While the device is locked only the unlock slider and the power key work; keys 1 to 6 are ignored (see [Lock screen input](#lock-screen-input)). A touch that wakes the device is the first points of the unlock slide (one drag unlocks, no second touch), see [Unlock by the slider](#unlock-by-the-slider).

### Soft keys

An app can define keys 2 and 3 itself with the `sys.softkeys` capability (`contract/capabilities.toml`). It is a capability, not a Lua helper: the label position and the reserved strip are the system's business (they have to line up with the physical keys), and the call, the event delivery and the clean-up on exit all use the existing app host routes (the same `subscribe` and data points as `net.status`'s `changed`), so no new system call exists. `weave.ui.softkeys(sk, { [2] = {label, fn}, [3] = {label, fn} })` does the call and the subscription together.

```lua
local sk = weave.need("softkeys")                 -- app.toml: [needs.softkeys] kind = "sys.softkeys"
local r = sk:set({ k2 = "完成", k3 = "下一題" })    -- r.usable_h = 764: the height the content may use
sk:on("press", function(e) -- e.key is 2 or 3, e.code is "click" or "long"
end)
sk:clear()                                         -- both keys are global again; usable_h = 800
```

- **Labels.** `set` replaces all labels; a key that is not given keeps its global function. A label is at most 8 characters (cut, never split inside a character). Call `set` before drawing; the strip only appears with the next `show`.
- **The strip.** While at least one label is set, the system reserves the bottom 36 px (`y` = 764 to 800): on every `show` it appends, on top of the app's scene, a white rectangle that wipes the strip, a 1 px rule at `y` = 764, and the labels, centred at `x` = 240 (key 2) and `x` = 400 (key 3), directly above the physical keys. Anything the app draws into the strip is hidden. With no label, nothing is drawn and the app has the full 800 px. The strip is composed in C next to the status bar (`firmware/ew_system/chrome.c`; `softkeys.c` keeps only the labels), so every app gets the same strip and the same usable rectangle: `sk:set` returns `rect`, the area below the status bar and title row and above the strip (`usable_h` is the strip's top edge).
- **Events.** There is one routing path, `keyroute` (`firmware/ew_system/keyroute.c`): before each key event the system tells it which physical keys the foreground app has overridden (a label is set and the app subscribed to `press`); an overridden key becomes the action `EW_KACT_SOFTKEY` (the app gets `press`, `click` or `long`, instead of `PREV` or `NEXT`; its `down` and `up` are swallowed), every other key keeps its global action. No app id is special-cased in C. If the app set a label but did not subscribe to `press`, the key stays global (a key never disappears). The volume keys stay global paging (or `VOL+`, `VOL-`), the 5 and 6 keys have no spot for a label on screen, so they are not part of this API.
- **Lifetime.** Labels belong to the foreground app and are cleared when it exits or another app comes to the front.
- **Budget.** The chrome adds up to about 20 elements to a scene (status bar 11 to 13, title row 3, the strip 3 to 5; the scene limit is 128), so an app keeps about 100 for itself.
- **Which keys an app can receive.** Keys 2, 3, 5 and 6 only: as `NEXT` and `PREV` (`input.button`, events `down`, `up`, `click`, `long`; keys 5 and 6 are the same two while the volume keys are set to `翻頁`, and `VOL+`, `VOL-` while they are set to `調音量`), or as soft key `press` events for keys 2 and 3. Keys 1, 4 and 7 never reach an app.

## Pages

Reference images (pixel-exact, produced by the simulator and compared byte for byte in the tests) are linked per page and listed at the end.

### Home (three panels)

The home is a pivot in the style of Windows Phone: three panels side by side in a fixed order with no wrap-around, `通知 | 首頁 | App`. One system app (`firmware/sysapps/home`) draws all three. It is a single source: the old separate notifications page and all-apps page are not home destinations any more. The ids `applist` and `notify` no longer exist and there is no alias: nothing in the repository, on the Hub or in the example apps launches them. The only system path that opens a panel directly is the long press of key 1 (`通知`).

```
+--------------------------------------+
| 14:05                  (bell) wifi 55%|   status bar (drawn by the system)
+--------------------------------------+
| 通知  [首頁]  App               設定 |   pivot header: the current title is bold and large
+--------------------------------------+
| 11月24日 星期二      (首頁 panel only)|   date line, 28 px
|   (the content of the current panel) |
|                                      |
+--------------------------------------+
|               o  (*)  o              |   page dots: 通知 | 首頁 | App
+--------------------------------------+
```

- **Boot and home key.** The device boots into `首頁`. Key 1 always returns to `首頁` (the long press opens `通知`).
- **Header.** The status bar stays on top. Below it the pivot header `通知  首頁  App` is left-aligned: the current title is 28 px and bold, the others 16 px. Tapping a title jumps to that panel. Tapping the bell in the status bar jumps to `通知` (the system delivers the tap as the `bell` event of `ui.chrome`, because the home page subscribed to it). The header sits 16 px below the status bar rule on all three panels (the bold title is never clipped), and the right end of the header row belongs to the panel: `設定` on `首頁`, `全部看過了` on `通知`, nothing on `App`.
- **Page dots.** `○ ● ○` at the bottom centre; when a panel has more than one page, `2 / 3` sits at the bottom right.
- **Swipe.** A horizontal swipe of at least 100 px with `|dx| > 2 * |dy|` moves one panel; swipe left goes to the right. It is judged in C (`firmware/ew_system/ew_pivot.c`, next to `ew_swipe`, tested in `tests/test_ew_pivot.py`) and delivered to the app as the `swipe` data point of `input.touch` (`{dir, x, y}`). The system only judges the swipe when the foreground app subscribed to it, so no other app loses touch events. It fires on the `move` that crosses the threshold, not on release, and swallows the rest of that contact (no stray tap after it). The swipe is never read on the lock screen, where only the unlock slider counts.
- **Overflow.** When a panel has more content than one screen, a vertical swipe (finger up = next page) or keys 2 and 3 page within the panel. Key 3 on the last page moves to the next panel, key 2 on the first page to the previous panel (landing on its last page). There is no wrap-around.
- **No relaunch per switch.** Switching panels or pages does not restart the Lua app. The three data sets (widgets, app list, notifications) are read once and kept; every drawn page is kept too and reused until the data changes (every minute, a connection flip, `全部看過了`). A switch hands a drawn page to the screen: one partial refresh. The key 1 press and a launch from another app do restart the home (it runs the widget snapshot pass first).
- **`首頁` panel.** Today's widgets (see below) with the `設定` button at the top right (a 96 x 48 frame at `x` = 364, `y` = 52; the touch target is 112 x 52). The date `11月24日 星期二` is its own line below the header (28 px, left-aligned at `x` = 20, `y` = 106), so the header row holds only the three titles and the button; the widgets start at `y` = 158.
- **`通知` panel.** Three groups: `需要決定` (a black frame, things that need a decision; the row shows the title and, when known, the time), reminders, and others, with an unread dot; `全部看過了` is on the header row. The empty state is the single line `目前沒有通知`. Today the system posts one kind of notice (a new system version, in the others group).
- **`App` panel.** A grid of three columns of tiles (the 48 x 48 app icon from `app.toml` `icon`, or the default icon: a rounded black square with the first character of the name; the name; a small tag for apps that come from the SD card or run on the host), 12 per page. Tap opens the app, a long press opens that app's settings (the page does not say so). Hidden system apps (the home itself, the standby page, edit home) are not listed.
- Reference images: [home.png](metalio-ui/v0.2.12/home.png), [notify.png](metalio-ui/v0.2.12/notify.png), [applist.png](metalio-ui/v0.2.13/applist.png); variants [no widgets](metalio-ui/v0.2.12/home-default.png), [remote widgets offline](metalio-ui/v0.2.12/home-offline.png) and [empty notifications](metalio-ui/v0.2.12/notify-empty.png).

Widgets on the `首頁` panel: today's information, one card per widget, from `y` = 158 to 748: two columns of small cards (214 x 120) or one full-width card (440 x 100), 12 px apart. A widget is the last snapshot an app published (`ui.widget`); an app that is not running still shows its last card, marked with its age after 30 minutes. A remote app that is offline is shown greyed. Widgets with no data are not drawn.

- The status bar and the `本機` widget follow the connection at once: when Wi-Fi or the Hub connects or drops, the system sends the foreground app a `changed` event on `net.status` (`{link, online, hub}`, only when something really flips), and the home refreshes its snapshots without waiting for its one-minute timer. A flip also makes the next local-card snapshot pass run even if the last one was less than 20 seconds ago. When nothing flips, nothing is redrawn.
- Tap a widget: open its app. Long press on an empty place of the `首頁` panel: edit home.

### Standby (lock screen)

Shown when the device goes idle (3 minutes by default) or a short press of the power key locks it (see [Lock screen input](#lock-screen-input)). See [standby.png](metalio-ui/v0.2.19/standby.png).

- Date (16 px, `x` 32, `y` 36), a 96 px clock (`x` 28, `y` 62), a rule, then the same widget snapshot as the home page (the widgets that have data; nothing is invented), except the cards that describe the device in use (`live`: the `本機` card with battery, Wi-Fi and Host; it is made when the home opens, so it cannot be true while the device is locked).
- **Last sync, not a live state.** At the right end of the date line (right edge `x` 448, same `y` and size) the lock screen shows `同步 14:03`, the time of the last sync (`last_sync` of `net.status`). While locked the radio is off, so a Wi-Fi or Host indicator would only be a guess. A sync is a window that reached the Host, the moment the lock began while the Host was connected, and, with the sync mode `即時`, every minute. Nothing is written until there has been a sync. The status bar of the unlocked screens stays live. See [standby.png](metalio-ui/v0.2.19/standby.png).
- Near the bottom, the unlock slider: a rounded track 64 px high (`x` 32 to 448, `y` 668 to 732), a filled knob with a white chevron at its left end, and the text `滑動解鎖 ›` centred in the track. Below it, at the bottom right, the battery. The widgets stop above the slider.
- **The clock block is the system's.** The date and the time are not drawn by the lock screen app: the system layer adds them, in C, to every scene of the lock screen (`firmware/ew_system/lockscreen.c`, composed in `scene_compose.c`). The lock screen app draws the widgets, the rule, the slider and the battery; it has no timer.
- **The minute.** Every minute the system redraws the clock block and nothing else: no Lua runs and no radio is needed. The node compares the new picture with the one on the panel, so the refresh covers only the glyphs that changed (the time; the date line only when the date changes). While the device sleeps, the power loop wakes the CPU at the minute boundary for it (see [metalio-power.md](metalio-power.md), T0); with the USB cable attached the system's own minute timer does it. Every tick writes one log line with the redrawn area and the refresh mode (`lock tick 14:06 redraw=233,102,50,73 area=0% mode=partial why=partial debt=256 ms=70`).
- **The paused clock.** Before a deep sleep, when no minute can tick any more, the time becomes `--:--` (one partial refresh with the `ambient` hint; no label, no sentence). It is the same refresh as a tick, so it costs one small update; a wrong time can never stay on the screen. If the reason goes away (a charger is plugged in) the time comes back. See [standby-paused.png](metalio-ui/v0.2.19/standby-paused.png).
- **The widgets and the battery** are drawn when the lock begins and once after each sync window (the system starts the lock screen app again; nothing is refreshed when nothing changed). A tick never touches them.
- The lock screen app takes no touch itself: the system decides the gesture, see below.

### Edit home

Opened by a long press on an empty place of the `首頁` panel. Each card can move up or down or be removed; a list `還可以加的` shows apps that offer a widget but are not on the home page; `恢復預設` and `完成`. Five cards per page; middle and right keys page. There is no instruction line on the page. See [homeedit.png](metalio-ui/v0.2.10/homeedit.png).

### Settings

One level of menu plus sub-pages. The menu rows are `網路`, `按鍵`, `顯示`, `省電`, `通知`, `App`, `系統與更新`, each with one line of current state (data only, no explanations). A sub-page has a title with `‹` (back one level), and blocks that are laid out in order and paged when they do not fit. Every choice is a segmented button of a few big options; a change is stored and applied at once.
See [settings.png](metalio-ui/v0.2.12/settings.png).

- Keys page: a diagram drawn like the real device, outline only, 1 bit. A portrait rounded body about 0.59 wide to high (150 x 254 px). The screen is inset with a thin even border on the top, left and right and takes the top 82% of the body. The bottom bezel holds only the three cover keys: the orange round key 1 at the left (a solid disc, as the panel has no colour) and, in the right 55% of the bezel, two equal horizontal pills (half-tone fill), the middle one is key 2 and the far right one is key 3. They are placed in the physical order, not by the touch chip's fixed coordinates (see `[pins.vkeys]` in the board file). On the right edge, protruding slightly, from top to bottom: the short side key 4 (18-23% of the body height), the long volume rocker 5 and 6 with a divider in the middle (33-50%), the small power key 7 (60-63%). The labels 1, 2 and 3 sit below the body, each centred under its key; 4 to 7 sit to the right of the side keys, outside the body; nothing is written inside the body. Beside the diagram only the global functions: `1 主畫面`, `2 上一頁`, `3 下一頁`, `4 個人助理`, `5/6 音量`, `7 電源 待機；長按關機`; below it the one choice, the volume keys (`翻頁` or `調音量`). [settings-keys.png](metalio-ui/v0.2.17/settings-keys.png).
- Display page: the automatic afterimage clearing (`少`, `平衡`, `多`), and the action button `清除殘影` which does one full refresh now. [settings-display.png](metalio-ui/v0.2.10/settings-display.png).
- Power page: the standby time (`1 分鐘`, `3 分鐘`, `10 分鐘`), the sync frequency (`同步`: `即時`, `每 15 分鐘` (default), `每小時`; `即時` keeps the Wi-Fi link while locked and costs the most) and the battery. The sync frequency belongs to the Host group once SET-1 splits the settings; the page builds its choices from a list of setting keys, so moving it is one key. Nothing else is written on the page; how to wake up from standby is in [Unlock by the slider](#unlock-by-the-slider) and [Lock screen input](#lock-screen-input). [settings-power.png](metalio-ui/v0.2.19/settings-power.png).
- Notifications page, network page, apps list and system page: [settings-notify.png](metalio-ui/v0.2.10/settings-notify.png), [settings-net.png](metalio-ui/v0.2.10/settings-net.png), [settings-apps.png](metalio-ui/v0.2.12/settings-apps.png), [settings-sys.png](metalio-ui/v0.2.10/settings-sys.png).
- App settings: an app declares its options in `app.toml` (`choice`, `toggle`, `number`, `text`) and the system draws the page, always the same way, with the permissions at the bottom (read only; the system manages them) and `恢復預設`. [settings-app.png](metalio-ui/v0.2.10/settings-app.png) and [settings-app-about.png](metalio-ui/v0.2.12/settings-app-about.png).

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

- Standby: `時間每 10 分鐘更新一次（墨水屏省電）`. The lock-screen clock was refreshed every 10 minutes to save e-ink power and battery; it is refreshed every minute since PWR-2 (the sentence is gone for good).
- `首頁` panel, empty state: only `還沒有小工具` stays; the sentence that apps publish widgets is gone (widgets are the last snapshot an app publishes, see Home).
- `App` panel: `長按一個 App 看它的設定`, and the one line `沒有設定頁` that used to appear next to the title when the long-pressed app had none. A long press opens the app's settings; if the app has no settings page nothing happens.
- Notifications: the empty-state sentence about reminders, host news and decisions; and on a decision row `還不能在這裡選，請到手機或主機上決定`. Decisions cannot be answered on the device yet; they are answered on the phone or the host.
- Edit home: the header line about how to open the page and what the buttons do, `點「完成」離開`, and `（中鍵、右鍵翻頁）`. A long press on an empty place opens the page, the card buttons move or remove a widget, widgets come from apps, and the middle and right keys page.
- Settings menu footer: that every item has only a few big options, and that updates are pushed by the host and a new version that does not start rolls back by itself. The menu rows also lost `4G、借網路 還沒開放`, `側上鍵：個人助理` and `其他：只列出`.
- Settings, network: the order Wi-Fi, 4G, borrowed network (tried in that order, switched automatically); that a new network's password is typed in the phone assistant or on the host; that borrowing a network goes over Bluetooth to the host or the phone, is slow and only enough for text data.
- Settings, keys: `只有 2、3、5、6 能給 App 換頁。左鍵、側上鍵和電源鍵永遠是系統的…`. Only keys 2, 3, 5 and 6 can be given to an app; the left, side top and power keys always belong to the system (the left key always gets home, the side top key opens the assistant and does nothing if none is installed). The legend entry for key 4 also lost `（預留）`. The legend no longer lists the long-press extras (`左 長按＝通知`, `中 長按＝跳到第一頁`, `右 長按＝連續翻頁`); keys 2 and 3 are global previous and next page only, and an app that defines them prints the function above the key.
- Settings, display: `電子紙畫面用久了會留下淡淡的殘影。`, `清除得越多，畫面越乾淨，但更常整頁閃一下、也比較耗電。「平衡」是建議值。` and the section `現在就清 · 整頁刷新一次`. Afterimages build up on e-paper; clearing more often keeps the panel cleaner but flashes more and costs power; `平衡` is the recommended value. The `清除殘影` button does one full refresh.
- Settings, power: the sentences that the device goes to standby after the idle time, keeps the last page, and wakes by sliding the slider or pressing any key with the previous screen intact (any key no longer unlocks; see [Lock screen input](#lock-screen-input)).
- Settings, notifications: that only decisions vibrate and the rest only list in the notification centre, `其他通知 只列出`, and that the notification sources are not connected yet.
- Settings, apps: the legend `內建 = 系統帶的 · 遠端 = 在主機上跑。點一個 App 看它的設定。` (built in means shipped with the system, remote means running on the host).
- Settings, app page: the sub-labels `App 宣告的` (options) and `系統管，App 改不了` (permissions are managed by the system), the hint `在主機或手機上改` under a read-only text value (the device has no keyboard), and the long sentences for an app with no settings page or no options (now `沒有設定頁`, `沒有可以調的選項`).
- Settings, system: `（含這一次）` after the boot count, `時鐘還沒校準，算不出來` (now `時鐘未校準`), and the footer about updates.
- Low battery notice: `即將關機，請充電`. Low battery shutdown picture: `請先充電，再按住電源鍵開機` (now the same `按住電源鍵開機` as a normal shutdown).

## Unlock by the slider

The standby page used to unlock on any touch, which unlocked the device by accident; then on a swipe up. Now it shows a visible slider and only dragging its knob from left to right unlocks it, which is more intuitive. The rule is a small pure function, `ew_swipe` (`firmware/ew_system/ew_swipe.c`, the file name is kept), tested in `tests/test_ew_swipe.py`.

The gesture is judged in C, so the slider rectangle is a set of fixed constants in `firmware/ew_system/metalio/metalio_shell.h` (the lock screen layout of the shell, `ew_shell.h`; `EW_SLIDER_X`, `EW_SLIDER_Y`, `EW_SLIDER_W`, `EW_SLIDER_H`) and the standby app draws the track at the same numbers (the `SLIDER` table at the top of `firmware/sysapps/standby/main.lua`); a test compares the two. A system call that registers the rectangle would add a new contract method and a state that can go stale, for a slider that only exists on this page and never moves.

| Constant | Value | Meaning |
|---|---|---|
| `EW_SLIDER_X`, `EW_SLIDER_Y`, `EW_SLIDER_W`, `EW_SLIDER_H` | 32, 668, 416, 64 | The track, just above the battery line |
| `EW_SLIDER_MARGIN` | 24 px | The first seen point may be this far above or below the track (a finger does not have to be exact) |
| `EW_SLIDER_START_PCT` | 70 | The first point the system sees must be in the left 70 percent of the track. It is not necessarily the knob: after a touch wake the chip needs a moment before it reports, and the finger is already part-way along |
| `EW_SLIDER_REACH_PCT` | 80 | The finger must reach 80 percent of the track width |
| `EW_SLIDER_MIN_TRAVEL_PX` | 100 px | At least this far to the right of the first seen point, so a tap or a jitter anywhere on the track never unlocks |
| `ew_swipe_dominance` | 2 | Horizontal movement must dominate: `|dx| > 2 * |dy|` |

- The start of a contact is the first point the system sees, whether a `down` or a `move`. When a touch also wakes the chip from light sleep, the first `down` can be lost; the first `move` is then the start, so the drag that woke the device counts. A contact whose first seen point is outside the start area never unlocks, however it moves afterwards.
- It unlocks on the `move` that crosses the threshold (the finger does not have to lift); a single big jump is judged on `up`. One contact unlocks once. There is no knob animation and no intermediate refresh: an e-paper refresh is expensive, so the screen changes once, when the device unlocks.
- Taps, short drags, drags elsewhere, drags whose first point is right of 70 percent, drags shorter than 100 px, right-to-left drags and vertical or diagonal drags are swallowed: nothing happens and nothing is redrawn.
- The rest of the contact that unlocked is swallowed too, so it never reaches the app that comes back.
- Physical keys do not unlock any more: see [Lock screen input](#lock-screen-input). A short press of the power key does.
- Whatever was in the foreground before standby comes back, including a remote app (`~remote`).
- Firmware wiring (one drag from light sleep must be enough). The system layer is the only owner of the lock (`ew_system_lock_state`: off, pending, on; `since`); the power loop asks every tick and keeps no copy, and it takes no decision from what it asked. A touch (or a wake source that has already gone away again, which is almost always the short touch interrupt) does not unlock and does not bring up Wi-Fi; the board layer starts reading the touch chip at once, at the factory rate (every 10 ms, 5 bytes from register `0x02`), and keeps reading for 150 ms after the last interrupt or contact even when the chip does not answer yet (it needs a few tens of ms to wake). Every point goes to the slider rule above. Nothing is swallowed on wake. A contact that is not a slider drag lets the device go back to sleep 4 seconds after the last touch (`EW_POWER_TOUCH_IDLE_MS`, it was 15 s) without Wi-Fi ever coming up; unlocking brings Wi-Fi up. The power key also wakes the device and unlocks it (`ew_system_power_wake`: the press that woke the CPU, whose click the board layer swallows, unlocks if locked and never locks); the side key and the volume keys are not wake sources while locked.
- Boot is locked: see [Locked at boot](#locked-at-boot).
- The track corners use the contract's largest rectangle radius (8), so the track is a rounded rectangle rather than a pill.

## Lock screen input

While the device is locked it accepts exactly two things: the unlock slider and the power key. Everything else is ignored and causes no redraw:

- the bottom bezel touch keys 1, 2 and 3, the side key 4 and the volume keys 5 and 6 (every press: down, up, click and long);
- a touch that is not a drag of the slider (a tap anywhere, a short drag, a drag elsewhere).

The power key. A short press is an input of the system layer like the slider is, not a message from the power loop: the power loop forwards it as it is (`ew_system_power_click`, the event `EW_EV_POWER_CLICK`) and the event is judged when the system layer handles it, in order with every other input, from the lock state of that moment: with the lock off it locks, with the lock requested or on it unlocks back to the previous page. So a press right after an unlock (by the slider or by the power key) locks, two quick presses lock and unlock in the order they were pressed, and a press while the lock screen is still being drawn unlocks. Nobody decides from a snapshot of the lock state that is older than the queue. A short press always toggles: an app's `keep_awake` and a running OTA do not veto it (they only stop the power policy from locking by idle and from sleeping). A long press shuts down (the power loop; it is ignored during an OTA). The rescue combo (hold volume down for 5 seconds, pressed within 5 seconds of boot) stays valid while locked, so a boot after a deep sleep or a crash can still reach the rescue image; it is judged in one place at the door of the system layer (`firmware/ew_system/rescue.c`, called first in `ew_system_post_key`), not as an exception inside the lock rule. The rule lives once, in the system layer next to the lock state (`locked()` in `firmware/ew_system/ew_system.c`): keys are dropped in `ew_system_post_key` before they are queued, so the HOME key cannot even abort the running app, and the touch branch of the input handler feeds only the slider gesture while locked. It replaces the old rule "any physical key unlocks" and the machinery that swallowed the key that had unlocked (`swallow_key`). The key is dropped from the moment the lock is *requested*, so a key pressed while the lock screen is still being drawn is dropped too.

A key press also no longer wakes the device from light sleep: the wake sources while locked are the touch interrupt (the slider) and the power key; the volume keys and the side key are not enabled (`power_main.cpp`, `do_light_sleep`).

Tests: `tests/test_sys_home.py` (every key as down, up, click and long; a tap outside the slider; the slider and the power key unlock; keys work again after the unlock; the power key right after a slider unlock or a power key unlock locks; two quick presses; a press while the lock screen is drawn; a press with `keep_awake` set; the wake press), `tests/test_lock_screen.py`.

## Locked at boot

A deep sleep wake is a reboot, and it used to land on home, which skipped the lock. One rule decides it, in one place (`ew_boot_locked` in `firmware/ew_system/power_policy.c`, used by `ew_system_start` when it picks the first foreground app): **the device always boots locked** (the standby page, the slider), with two exceptions where the owner is present: the first power-on after a shutdown (reset reason power-on), and a software restart (a firmware update) when the device was not locked before the restart. Deep sleep wake, panic, watchdog, brown-out, an unknown reason, a restart while locked, and a lock state that cannot be trusted all boot locked. A locked boot goes straight to the standby page (home is not drawn first); sliding then opens home. After a deep sleep wake the device stays awake at least 15 seconds (`EW_POWER_BOOT_LOCK_MS`) so the slider can be seen and used.

The lock state that survives a restart is one word in RTC no-init memory (magic plus one bit), written by the system layer whenever the lock changes; a power loss makes it invalid, which reads as "unknown". When the device is powered by USB at the time of a shutdown, the power-off pulses cannot cut the power and the device deep-sleeps instead; its next wake is then a deep sleep wake and boots locked.

## Refresh strategy

The panel is an SSD1677 e-paper, 800 x 480. A partial refresh takes about 0.56 s regardless of the area, a full refresh about 1 s and it flashes. The values live in `boards/metalio-e-ink4.toml` and the decision is one shared pure function (`node_refresh_decide` in `firmware/node_core/node_refresh.c`), so the simulator and the device behave the same.

- Pages refresh partially: only the rectangle that changed is sent, and a page turn (about 80 percent of the screen) is still partial when the screen is clean. Nothing is sent when the picture did not change, so a swallowed touch, a refused tap or an unchanged clock costs nothing.
- **Ghost debt replaces the fixed count.** The screen is a grid of 16 x 16 pixel tiles (30 x 50 tiles, 3000 bytes of RAM, one ledger inside the node core, `node_ghost` in `node_refresh.c`). Every partial refresh adds to each tile one unit of debt per pixel that changed (black to white or white to black) inside that tile, so a tile flipped completely costs 256. A full or fast full refresh clears the debt of the tiles it covers, and since the SSD1677 always drives the whole panel in a full refresh, that is the whole ledger. Nothing else touches the debt: there is no counter of partial refreshes, no accumulated area and no timer.
- **Cleaning rides along with a real update; there is no standalone cleaning refresh.** For every update the node computes the changed rectangle and then decides, in this order:
  1. The page asked for it (`refresh="full"`), the panel content is not trusted (the first picture, after a failed refresh) or the board has no partial refresh: full refresh.
  2. The update is **large** (the changed rectangle is at least 40 percent of the screen: a panel switch, a page turn, opening an app, the lock screen) and the highest debt anywhere on the screen is at least `ghost_low`: **fast full refresh, `why=piggyback`**. The user is watching the content change anyway, so the cleaning costs no extra flash.
  3. The update is **small** but the highest debt among the tiles it touches is at least `ghost_hard`: fast full refresh, `why=debt`. This is the only full refresh that interrupts a small change. The factory driver has no full-refresh waveform for a single window (a full refresh always drives the whole panel), so there is no region full refresh to use.
  4. Otherwise: partial refresh, `why=partial`, even if the debt elsewhere is high.

  An update that carries the hint `refresh="ambient"` (below) skips rule 2: it never rides a wash along and only rule 3 can make it a full refresh.
- **The lock screen is ambient.** Entering standby, the minute tick and the update that draws the previous page back at unlock all use partial refresh; the debt is washed only when the touched tiles reach `ghost_hard` (rule 3, a fast full refresh, `why=debt`). They carry the refresh hint `ambient` (`RefreshMode` in the contract) from the system layer: `ew_scene_compose` writes it into the show request when the foreground app is the lock screen, and for the first show after an unlock (the unlock itself, not what the user does next); `lockscreen.c` decides, `node_refresh_decide` is the only place that turns the hint into a mode, and no code in the refresh path knows an app. A stronger request of the app (`full`, `partial`) is kept. Why: nobody is watching a lock screen change, so a black flash that "rides along with a change the user is watching" has no user to hide behind. There is no idle timer and no wash "after the user stops": if the user does nothing the panel does not move.
- **An hour of ticks.** Sixty ticks touch the same glyph tiles; the debt of those tiles grows by a few hundred pixels a minute, so the hard limit (1024) is reached several times an hour (`tests/test_lock_screen.py` counts 8 fast full refreshes in one simulated hour, 52 partial). There is no hourly clean timer: the cleaning is exactly this debt rule, and the tuning knob is `ghost_hard` (the setting `殘影清除`, and the bench in `docs/metalio-epd-bench.md`).
- Thresholds (Metalio, in debt units = pixels): `ghost_hard = 1024` (the same tile flipped completely four times, which is also the worst case of the old "4 partial refreshes in a row") and `ghost_low = 512` (the same tile flipped completely twice, half of the hard threshold). They are starting values; they are tuned from the device log, where every refresh writes `epd plan mode=… why=… rect=… area=<changed area as percent of the screen>% debt=<highest debt when the decision was made>` (`fast` appended for a fast full refresh) and every interaction `lat … why=… area=…% debt=…`.
- The setting `殘影清除` (Afterimage clearing) scales both thresholds: `少` (less) 200 percent (hard 2048, low 1024), `平衡` (balanced, default) 100 percent (hard 1024, low 512), `多` (more) 50 percent (hard 512, low 256). So the setting says how much ghost is tolerated before a full refresh, not how many refreshes in a row. The mapping is `k_ghost_scale_pct` in `firmware/ew_system/prov_settings.c`; the scaling is `node_ghost_limit`.
- With `ghost_low = 512` a panel switch carries the fast full refresh only after the same area has been swapped about two to three times (a switch changes a tile by up to 256, usually less). In the host test of the home panels (notify, home, apps) the pattern is three partial switches, then one fast full, then three partial again. A quick flash on every second switch would be the black flash the owner did not want, which is why the default is not lower. Raise or lower `ghost_low` from the device log (`area` and `debt` on every refresh).
- The debt survives light sleep and power loss: it is appended to the stored picture (the same `fb` record, 3000 bytes after the 48,000-byte picture, written before every refresh) and restored with it. A picture without a ledger (stored by an older firmware) is treated as very dirty once, so the first update after the upgrade is a full refresh and the ledger starts from zero.
- Manual clearing is an action, not a key: the `清除殘影` button on the display page asks the system for one normal full refresh (`FULL`) of the page on screen. It does not change the automatic setting.
- The shutdown pages are full refreshes by nature. The lock screen is not: it is ambient (above), and its clock changes by a partial refresh of its own glyphs every minute.
- The home refreshes only what changed: a panel switch is one refresh of the page that differs, and the cards whose snapshot changed. Apps are not kept running in the background to update widgets; the system reads the last snapshot and, for a short moment before the home page opens, lets the local card app run quietly to publish its numbers.
- The decision and the debt arithmetic are tested without a device: `tests/test_ghost_debt.py` (the pure functions), `tests/test_epd_refresh.py` (the simulator and the Linux C node make identical decisions), `tests/test_epd_system_wiring.py` and `tests/test_interaction_latency.py` (through the system layer).

## Interaction latency

Every input that makes the panel refresh writes one log line with four timestamps (device milliseconds): `lat kind=tap in=84210 drawn=84251 epd_start=84253 epd_end=84903 total=693 mode=partial why=partial area=0% debt=0` (`in` is the moment the input task posted the touch or key, `drawn` the moment the app's scene reached the framebuffer, `epd_start` and `epd_end` bracket the synchronous panel refresh, `total` is `epd_end - in`). The line is for debugging over USB. The same four timestamps also go into a small histogram per kind (`tap`, `key`, `swipe`, `unlock`) and phase (input to drawn, drawn to the panel starting, the panel refresh), which the device sends to the Hub with the power record at every sync; `weave device health` turns it into a table of count, p50, p90 and maximum (see `docs/reference/sleep-cycle.md`, "Power record and interaction latency"). There is no periodic summary line any more. `full_in_use` counts full refreshes caused by an input that were neither something the page itself needed nor a cleaning that rode along with a large update (that is, `why=debt`); it should stay close to 0. The counts (`lat_inputs`, `lat_partial`, `lat_full`, `lat_full_in_use`) are also in `ew_system_info`.

- **Tap feedback is not drawn.** A pressed state would need its own partial refresh, and a partial refresh costs the same ~0.65 s whatever its size (the SSD1677 waveform time does not depend on the area). It would double the number of refreshes and delay the real result by 0.65 s, so a tap goes straight to its result (a panel switch, an app launch).
- **BUSY polling.** The panel driver polls the BUSY line every 1 ms for the whole refresh; it now polls every 1 ms for the first 100 ms and every 4 ms after that (a refresh takes 560 to 1020 ms), which cuts the wake-ups of that wait by about 70 percent for at most 4 ms of extra latency. The CPU stays at full speed during interaction.

## Reference images

All pages above, by the folder of the release that last changed them. The tests compare the simulator output with these images pixel for pixel; after a change, regenerate with `EW_UPDATE_REFS=1` on `tests/test_sys_home.py`, `tests/test_softkeys.py`, `tests/test_settings_screens.py`, `tests/test_shutdown_screen.py`, `tests/test_sysapps_host.py`, `tests/test_app_api.py`, `tests/test_ui_kit.py` and the example (`bin/weave app test examples/metalio-brief`; a changed picture is written to the newest folder, an unchanged one is not copied), then look at every changed picture before committing.

| Folder | Pictures |
|---|---|
| `metalio-ui/v0.2.19/` | PWR-3: the lock screen with the time of the last sync and without the local status card: [standby](metalio-ui/v0.2.19/standby.png); the same with the clock paused before a deep sleep: [standby-paused](metalio-ui/v0.2.19/standby-paused.png); the power page with the sync frequency: [settings-power](metalio-ui/v0.2.19/settings-power.png). They replace the older `standby.png` and `settings-power.png`. |
| `metalio-ui/v0.2.17/` | The keys page diagram redrawn to match the real device: [settings-keys](metalio-ui/v0.2.17/settings-keys.png). It replaces the older `settings-keys.png` in the v0.2.13 and v0.2.12 folders. |
| `metalio-ui/v0.2.13/` | The system chrome and the UI kit: [about](metalio-ui/v0.2.13/about.png), [homeedit](metalio-ui/v0.2.13/homeedit.png), [applist](metalio-ui/v0.2.13/applist.png) (app icons, default and drawn), the settings pages (all of `settings*.png` in that folder: the title row and back arrow are the system's now), [chrome-full](metalio-ui/v0.2.13/chrome-full.png), [chrome-bare](metalio-ui/v0.2.13/chrome-bare.png), [ask](metalio-ui/v0.2.13/ask.png) (the permission question), [ui-kit](metalio-ui/v0.2.13/ui-kit.png) (every part of `weave.ui`), [brief](metalio-ui/v0.2.13/brief.png) (the example app). Pages that look the same as before stay in their older folder. |
| `metalio-ui/v0.2.12/` | The pivot home: [home](metalio-ui/v0.2.12/home.png) (the `首頁` panel), [home-default](metalio-ui/v0.2.12/home-default.png), [home-offline](metalio-ui/v0.2.12/home-offline.png), [notify](metalio-ui/v0.2.12/notify.png) (the `通知` panel), [notify-empty](metalio-ui/v0.2.12/notify-empty.png), [applist](metalio-ui/v0.2.12/applist.png) (the `App` panel); [softkeys](metalio-ui/v0.2.12/softkeys.png) (an app with soft key labels set); the settings pages that changed: [settings](metalio-ui/v0.2.12/settings.png), [settings-keys](metalio-ui/v0.2.12/settings-keys.png), [settings-apps](metalio-ui/v0.2.12/settings-apps.png), [settings-app-about](metalio-ui/v0.2.12/settings-app-about.png) |
| `metalio-ui/v0.2.10/` | [standby](metalio-ui/v0.2.10/standby.png) (the unlock slider), [homeedit](metalio-ui/v0.2.10/homeedit.png), [settings-net](metalio-ui/v0.2.10/settings-net.png), [settings-display](metalio-ui/v0.2.10/settings-display.png), [settings-power](metalio-ui/v0.2.10/settings-power.png), [settings-notify](metalio-ui/v0.2.10/settings-notify.png), [settings-sys](metalio-ui/v0.2.10/settings-sys.png), [settings-app](metalio-ui/v0.2.10/settings-app.png), [lowbatt](metalio-ui/v0.2.10/lowbatt.png), [shutdown-lowbatt](metalio-ui/v0.2.10/shutdown-lowbatt.png) |
| `metalio-ui/v0.2.9/` | [shutdown](metalio-ui/v0.2.9/shutdown.png), [shutdown-volkeys](metalio-ui/v0.2.9/shutdown-volkeys.png), [shutdown-todos](metalio-ui/v0.2.9/shutdown-todos.png) |
| `metalio-ui/v0.2.8/` | Shutdown and low-battery pictures before the side top key became the assistant |
| `metalio-ui/v0.2.7/` | Settings pages (network, notifications, apps, system, app settings); the older versions of the settings, keys, display and power pages |
| `metalio-ui/v0.2.6/` | [about](metalio-ui/v0.2.6/about.png); the older home, notifications and standby pictures |
| `metalio-ui/v0.2.5/` | The first home and about pictures |
