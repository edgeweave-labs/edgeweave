# Metalio design direction

The overall direction of the Metalio E-Ink 4 PDA interface, written down so that an agent building an app or a screen can follow it without opening the owner's design canvas.
This page is about intent: the visual language, the copy rule, how the screens fit together, the icon family, the keys, and which canvas screens exist on the device. Exact constants, gestures and refresh numbers are in [metalio-ui.md](metalio-ui.md) and are not repeated here; the API an app builds with is in [../reference/app-api.md](../reference/app-api.md).
Decisions are in [SPEC-METALIO.md](../../SPEC-METALIO.md) (section 11); what is still to build is in [../metalio-backlog.md](../metalio-backlog.md).
Screen texts are shown in `code` because the device UI is in Traditional Chinese.

## Source and status

The owner designs the interface on a design canvas (27 artboards: 26 screens at 480 x 800 and one icon sheet at 720 x 800). Nobody else edits it. This page is the written form of the canvas as of 2026-11-25; when the two disagree about something that is already implemented, [metalio-ui.md](metalio-ui.md) and the code decide, and the controller takes the difference to the owner (see [Working with the canvas](#working-with-the-canvas)).

The canvas is a browser mock-up. It draws with web fonts, grey tones and radii that the panel cannot show, so read it for layout and content, and read this page for how to turn that into 1 bit pixels.

## Visual language

- **Canvas.** 480 x 800 pixels, portrait, black ink on white paper. The panel is 1 bit: a partial refresh (the only refresh used while the user works) cannot show grey. Grey exists only as a dither pattern (a 2 x 2 checker for a half tone), used sparingly: the half-tone fill of the grey key pills in the keys diagram, the shaded ground line in an icon. True 4-level grey is a property of the panel's slow full refresh and is reserved for photos (the frame and picture apps), never for interface. A canvas element drawn in light grey (secondary text, hairlines, disabled controls) means "quieter than the rest": on the device it is the same black ink at a smaller size, a 1 px rule, a dashed frame or a dither, and it is never a second tone of text.
- **One ink, no colour.** Black on white and nothing else. The canvas draws the owner's palette neutral and near-black for the same reason: there is no accent colour to spend.
- **Emphasis.** Only two tools: **bold** (the heavier weight, drawn on the device by painting the text twice, 1 px apart) and **inversion** (white text on a black fill). Inversion marks the one thing that needs attention or the chosen option: the selected segment of a segmented button, a primary button, a count tag, the card that needs a decision, the `遠端` tag on a host app. Strike-through marks a finished item. Never use colour or italics for emphasis.
- **Type.** Sizes come in families, not in a continuous scale: `16` px for labels, captions and ordinary button text; `20` px for larger button text and list text; `28` px for titles, row titles and the one key figure of a card; `96` px for the lock-screen clock. A page picks from these four; the exact rasteriser sizes are in [metalio-ui.md](metalio-ui.md). The canvas draws some captions at 13 to 15 px; on the device a caption is 16 px.
- **Stroke weights.** Frames and card outlines are 2 px. Separators between list rows are 1 px; the rule that closes a header or a list is 2 px; the rule under a group heading (`本機`) is thicker (3 px) because it names a group. Icons are 2 px. The one heavier frame (3 px) is the card of an error or a state that needs attention.
- **Corner radii.** Cards and buttons use the contract's largest rectangle radius, 8 px; segmented controls, small buttons and the unlock track use 6 to 8 px; small tags 2 to 4 px; the physical key pills and page dots are fully round. No sharp-cornered card and no larger radius: the scene contract limits `radius` to 8.
- **Dashed frame.** A 2 px dashed frame means "not live": a widget of a host app while the host is offline, an optional or addable item (`＋ 最新記事`), a nearby device waiting to be added, a service that is not available now.
- **Spacing.** The left and right page margin is 20 px. Content sits in a column of 440 px. Cards and cells are 12 px apart (8 px between the rows of a list of cards). The owner's canvas note sets 56 px as the minimum height of a touch target; use the shared widgets of the UI kit (rows, segmented controls, buttons) rather than drawing your own. One screen shows one screenful: no scrolling, only pages (the page mark `2 / 3` sits at the bottom right, page dots at the bottom centre).
- **Refresh-aware layout.** Because a partial refresh costs the same whatever its area, a page is designed to change as a whole when it changes: no hover or pressed state, no progress animation, no cursor. Anything that updates alone (a clock, a counter) has its own fixed rectangle so that only it is repainted.

## Copy rule

The owner's rule, set 2026-11-24: **no explanatory or caveat text on the device.** A screen has only:

1. titles,
2. data (a number, a time, a name, a state word),
3. action labels (`安裝`, `全部看過了`, `清除殘影`),
4. and at most one short line for an empty state (`目前沒有通知`, `還沒有小工具`, `沒有行程`, `連不到主機`).

No sentence that says why, how it works, what is recommended, what would happen or what is not possible. No instructions for gestures. No placeholder numbers. A page that has no data draws no card. If the reason is worth keeping (why a default is what it is, what a setting does), it goes into docs, and [Text left off the screen](metalio-ui.md#text-left-off-the-screen) in [metalio-ui.md](metalio-ui.md) is where removed sentences are kept with their reason. A new screen that needs a sentence to be understood is a screen to redesign, not to annotate.

Words are plain Traditional Chinese for a non-engineer: no ids, no UTC, no codes, no file names, no English jargon. Times are `14:05` or relative (`還有 55 分`); sizes and versions are data (`v1.0`, `28 GB`). A group heading is a noun.

## Structure

### Chrome: status bar and title row

The system draws the status bar and the title row on top of every app; an app picks a mode with `[ui] chrome` and is told its usable rectangle (the modes and heights are in [metalio-ui.md](metalio-ui.md#screen-and-shared-elements)).

| Mode | Use it for |
|---|---|
| `full` | An ordinary page: status bar plus a title row with `‹` (back), the title at 28 px and, when the app declares settings, a gear |
| `bare` | A page that draws its own header (the home pivot) |
| `fullscreen` | A page that owns the whole panel (the lock screen, a reader) |

Status bar, left to right: the clock; on the right the bell with the unread count, the network (Wi-Fi, `4G`, a borrowed network, or the struck-through mark when offline) and the battery. It carries state only, never text about the state. The canvas also shows the data-age or sync wording beside the network in some artboards; whatever the status bar shows is decided by the system layer, not by an app.

### Home: three panels

The home is a pivot with three panels in a fixed order and no wrap-around: `通知 | 首頁 | App`. The header lists the three titles; the current one is large and bold and the others small. Tapping a title jumps to it; a horizontal swipe moves one panel; page dots at the bottom centre show where you are; key 1 always returns to `首頁`. The device boots into `首頁`.

- **`首頁` (the middle panel) is a column of widgets.** A widget is a snapshot card an app publishes, in one of two sizes: a **small** cell (two per row) or a **full-row** cell (one per row, taller when it carries a list). A card has up to three lines: a small label (the app or the subject), one key figure or title at 28 px, and a small source or age line. The card is a tap target for its app. A host app's card turns into a dashed frame when the host is offline and keeps its last data; an app that is not running keeps its last card. Order and sizes are the user's: a long press on an empty place opens edit home (move up, move down, remove, `還可以加的`, `恢復預設`, `完成`), and an app's own settings page can choose `放在首頁`.
- **The `今天` widget** is always the first full-row cell: the date, the weather now and the day's range. It belongs to the `今天` app (APP-TODAY); tapping it opens the app, which shows today and the next days. The home page then stops drawing its own date line. The button `設定` sits at the right end of the home header; `全部看過了` sits there on `通知`; `App` has nothing there.
- **`通知` (left)** has three groups: `需要決定` (inverted card with the decision and its choices, the only group that vibrates), reminders, and others (quiet). An unread dot, a time and the source on each row; `全部看過了` clears them.
- **`App` (right)** is a grid of three columns, 12 tiles per page: the 48 x 48 icon over the name, in a 2 px frame; a small tag marks an app that lives on the SD card (`SD`) or runs on the host (`遠端`). Tap opens it; a long press opens its settings. Hidden system apps (the home page itself, standby, edit home) are not listed.
- **Page dots.** `○ ● ○` for the three panels; a panel with more than one page also shows `2 / 3` at the bottom right.

### The lock screen

The lock screen is the standby page: the date, a very large clock (the `96` px size), the same widgets as the home page, the battery, and at the bottom the unlock slider (`滑動解鎖 ›` in a rounded track with a black knob at its left end). Only dragging the knob to the right unlocks; nothing else on the screen reacts. The clock block is drawn by the system in C and is redrawn every minute with a partial refresh; the widgets are drawn once per sync window. The lock screen is "ambient": it refreshes quietly and never flashes just because it ticked. Details and constants: [metalio-ui.md](metalio-ui.md#standby-lock-screen), [Unlock by the slider](metalio-ui.md#unlock-by-the-slider), [Lock screen input](metalio-ui.md#lock-screen-input), [metalio-power.md](metalio-power.md).

### Settings

Settings is one level of menu plus sub-pages, drawn from the shared parts: rows with an icon, a name, one line of current state and `›`; sub-pages with the title row's `‹`; blocks laid out in order and paged when they do not fit. Every choice is a **segmented button of a few big options** (never a slider, never a free value), stored and applied at once. The menu is split into two groups with a heavy underlined heading each:

- **`本機`** (this device only): `網路` (the route in use, then Wi-Fi networks and the 4G slot), `按鍵` (the device diagram and the volume-key choice `翻頁` or `調音量`), `顯示`, `省電`, `App` (installed apps, where each is stored, remove, back to the previous version), `關於本機`. Nothing here shows a host state.
- **The host group** (everything about the connection to the host; its heading is the paired host's name, not a product name): the connection (state, last sync time, how often to sync `即時`, `每 15 分鐘` or `每小時`, whether to lend the network `自動` or `不借`), updates pushed by the host (`有新版` with a button), notifications from the host (`震動` or `只列出` for decisions, `只列出` or `不收` for the rest), apps that run on the host with the permissions each uses, and pairing (`解除配對`).

The split is built by SET-1; until then the implemented menu is the older single list (see [Screen inventory](#screen-inventory)).

### App settings, permissions, ask

- **App settings are declarative and drawn by the system.** An app declares `choice`, `toggle`, `number` and `text` options in `app.toml`; the system draws the page, always the same way, headed by the app name and its version and where it is stored. An app never draws a settings page. Two doors lead to the same page: the gear in the app's title row, and `設定` › `App` › the app. Host and phone can change the same options with `weave set`.
- **The page has fixed blocks, in this order:** the app's own options; `放在首頁` (does the app's widget appear on the home page); `權限` (read only for the app: `連網路`, `發通知`, `控制其他裝置`, each `自動`, `先問我` or `不允許`, or `用不到` when the app does not need that class); and at the bottom `恢復預設` and a way to the version page (`換回上一版`, `移除`). The system, not the app, owns the permission block.
- **The ask page.** The first time an app set to `先問我` needs a permission, the system replaces it with a page titled `權限`: the app name, what it wants (`想要連網路`), and two buttons, `允許` (inverted) and `不允許`. The answer is stored and the app restarts. It has no explanation.

### Shutdown and low battery

Both are drawn by C code, not Lua, so they work when everything else is broken, and they are full refreshes by nature. The **shutdown screen** is the picture that stays on the panel when the device is off: the device name tag at the top left, a card with when it was shut down and the battery at that moment, a card of the to-dos left open (only when there are some), the one action line for turning on, and **key labels at the physical positions of the keys**: four black tags on the right edge aligned with keys 4, 5, 6 and 7, three black tags at the bottom aligned with keys 1, 2 and 3, each with a white icon and the current role in words (`助理`, `下一頁`, `上一頁`, `電源`, `主畫面`). The labels follow the current key settings (volume keys given to apps change them). The **low-battery screen** is a full-screen battery icon, `電量過低`, and the percentage; after two seconds it shuts down with the low-battery variant of the shutdown picture. Neither shows a QR code or a brand.

### Errors and offline

Failure is shown as state and an action, not as an explanation:

- **Network.** The status bar shows which route is in use (Wi-Fi, 4G, borrowed) or the struck-through mark when offline. Data that depends on the host keeps its last value and its age; a host app's widget switches to the dashed frame and the app shows a short line (`暫時看不到`). The store shows only `連不到主機`; installed apps keep working.
- **An app stopped.** The system closes it, returns to the home page and names the app (`「倒數日」停下來了`) with two actions: `再開一次` (inverted) and `換回上一版`. No cause is printed. If the home page itself fails, the system draws a fallback page in C.
- **A permission refused** is the ask page; a refused permission later shows as `不允許` in the app's page.
- **Nothing to show** is the empty state of the copy rule: one short line, never an apology.

## Icons

Every app has a **48 x 48, 1 bit icon** (`icon.png` next to `app.toml`; the packager turns it into the 288-byte mask the panel uses, see [App icons](../reference/app-api.md#app-icons)). The art is drawn on the canvas artboard `AppIcons` (shown at 48 px and at twice the size so that the pixel structure can be judged) and is one family:

- a 48 x 48 grid, the drawing inside about 4 to 44 px, straight lines and mitred corners, no anti-aliasing;
- a 2 px stroke for every outline, no fills except small solid accents (an 8 x 8 square, a 4 x 4 dot) and a half-tone dither, used sparingly: one dithered area per icon at most, never a whole icon;
- no text, no letters, no numbers inside an icon;
- an icon says what the app is, not what it shows now: no live state in the art (live state belongs to the widget and to the `SD` and `遠端` tags, which are drawn by the grid, not by the icon);
- the same visual weight across the set, so a grid of them reads as one row of tiles.

The set on the canvas (14 icons): `今天`, `行程`, `待辦`, `記事`, `主機狀態`, `裝置`, `閱讀`, `通知`, `設定`, `關於本機`, `倒數日`, `家裡現況`, `相框/圖片` and `個人助理`. Today only the placeholders in `firmware/sysapps/*/icon.png` exist (generated by `tools/appicon.py placeholder` from the same rules); the final art replaces them under ICON-1, and an app without an icon gets the system default (a rounded black square with the first character of its name). The small interface icons (bell, Wi-Fi, gear, chevron, page dots, and the row icons in settings) are a separate 1 bit set in the UI kit, not the app icons.

## Keys and gestures

The device has seven keys. Exact positions, the touch coordinates of the bottom keys and the long-press behaviour are in [metalio-ui.md](metalio-ui.md#keys).

| # | Where | Global role |
|---|---|---|
| 1 | Bottom left, orange round | Home (long press: `通知`). Always the system's |
| 2 | Bottom middle, grey pill | Previous page; an app may give it a label and a function |
| 3 | Bottom right, grey pill | Next page; an app may give it a label and a function |
| 4 | Right side, top | Personal assistant (`assistant` app; nothing if none is installed). Always the system's |
| 5 / 6 | Right side, rocker | Next / previous page by default; the user may hand them to the app as volume (`調音量`) |
| 7 | Right side, below the rocker | Power: short press locks or unlocks, long press shuts down. Always the system's |

- **Soft keys.** The bottom keys are not redrawn on the screen. Only when an app gives key 2 or 3 its own function does the system print a short label (at most 8 characters) in a strip directly above that key (`‹ 前 7 天`, `下一題`); an app that does not do this shows nothing there. Keys 1, 4 and 7 never reach an app, and keys 5 and 6 have no spot for a label.
- **Gestures.** Horizontal swipe (about 100 px) switches the home panels; a vertical swipe or keys 2 and 3 page within a panel; a tap opens or selects; a long press on an app tile opens that app's settings and a long press on an empty place of `首頁` opens edit home. There is no pressed state and no scrolling. Tap targets are large and few.
- **Lock rules.** While the device is locked it accepts exactly two inputs: the unlock slider and the power key. Every other key and touch is ignored and draws nothing. The device always boots locked, except right after a shutdown or a firmware update done while unlocked.

## Screen inventory

Every artboard of the canvas, its purpose, whether it exists on the device, and the backlog item that builds the rest. Status words: **implemented** (the screen is a system app or C screen in `firmware/` and has a reference picture in [metalio-ui.md](metalio-ui.md)), **partly** (implemented, but the canvas shows more or something different; the notes say what), **designed only** (no code yet), **superseded** (replaced by another artboard; do not build it). A note about layout means the canvas is the target and the device follows when the item below it is built.

| Artboard (canvas title) | Purpose | Status | Notes and backlog item |
|---|---|---|---|
| `Main` (home, widgets) | The first home: widgets plus an `全部 App ›` link to the app list | superseded | By the three-panel pivot (`PivotHome`, `PivotApps`) |
| `AppList` (app list) | All apps as a grid, reached from the first home | superseded | By `PivotApps` |
| `Notify` (notifications) | The notification centre as its own page | superseded | By `PivotNotify`; answering decisions on the device is APP-NOTIFY |
| `PivotNotify` (home pivot: notifications) | Left panel: decisions, reminders, others | partly | Implemented in `firmware/sysapps/home`; decisions cannot be answered on the device yet (`現在`, `閒置再做`, `跳過`): APP-NOTIFY |
| `PivotHome` (home pivot: home) | Middle panel: the day's widgets and `設定` | partly | Implemented; the `今天` first card replaces the home's own date line under APP-TODAY |
| `PivotApps` (home pivot: apps) | Right panel: icon grid with `SD` and `遠端` tags | implemented | Final icon art: ICON-1 |
| `HomeEdit` (edit home) | Reorder, remove and add widgets | implemented | `firmware/sysapps/homeedit` |
| `Standby` (standby) | Lock screen: date, clock, widgets, battery | partly | Implemented (`firmware/sysapps/standby`, clock block by the system) with the unlock slider and the minute clock (PWR-2); the canvas artboard predates the slider |
| `Shutdown` (shutdown) | The picture left on the panel after shutdown, with key labels at the keys | implemented | `firmware/ew_system/shutdown_screen.c`; the low-battery screen has no artboard |
| `Settings` (system settings) | The settings menu, `本機` and host groups | partly | The implemented menu is one list with `通知` and `系統與更新`; the split is SET-1 |
| `SetKeys` (settings: keys) | Device diagram with key numbers, volume-key choice | implemented | Diagram redrawn to the real device (reference picture v0.2.17); SET-1 for the group |
| `SetNetwork` (settings: network) | The route in use, Wi-Fi networks, the 4G slot | partly | Wi-Fi page is implemented; 4G (NET-1) and the borrowed route (NET-2, NET-3) are not |
| `SetApps` (settings: apps) | Installed apps, storage, version, back, remove | partly | The list is implemented; per-app `換回上一版` and `移除` on the device follow the store work (APP-STORE, APP-3 backend merged); SET-1 for the group |
| `AppSettings` (an app's settings, drawn by the system) | Declared options, `放在首頁`, permissions, defaults | partly | Implemented as the `App 設定` page; the canvas has `放在首頁` with three sizes and a version page link (SET-1, APP-STORE) |
| `SetHost` (settings: host) | Connection, sync rate, updates, host notifications, host apps, pairing | designed only | SET-1; sync rate is PWR-3 |
| `Today` (the `今天` app) | Today's date and weather and the next days | designed only | APP-TODAY |
| `Todo` (to-dos) | To-do list with a filter and check boxes | designed only | PIM-2, after PIM-0 (the data source decision) |
| `Agenda` (agenda) | The next 7 days of events, page by key | designed only | PIM-1, after PIM-0 |
| `Notes` (notes) | Read-only list of notes, paged | designed only | PIM-3, after PIM-0 |
| `Devices` (devices) | Devices in the pool, actions from their capabilities, new devices nearby | designed only | APP-DEV |
| `Reader` (reader) | A web article, one page at a time | designed only | APP-READ (low priority) |
| `States` (errors and offline) | Network marks in the status bar, an app that stopped, a host app offline | partly | Status bar marks, the dashed offline widget and a one-line notice for a stopped app exist; the stopped-app card with `再開一次` and `換回上一版` has no backlog item yet |
| `AppIcons` (app icons) | The icon family at 48 and 96 px | designed only | ICON-1 (placeholders in use) |
| `Store` (store) | The host's app catalogue, with `有更新` first | designed only | APP-STORE |
| `StoreDetail` (store: app details, choose where to install) | One app: description, needed permissions, SD card or internal | designed only | APP-STORE |
| `StoreInstall` (store: installing) | Progress of download, check, swap; cancel; open | designed only | APP-STORE |

Screens that are implemented but have no artboard: the **about page** (`關於本機`, `firmware/sysapps/about`), the **ask page** (`權限`, `firmware/sysapps/ask`), the **low-battery screen** and the **stopped-app notice**. They are shown in the reference pictures of [metalio-ui.md](metalio-ui.md#reference-images). A change to one of them goes on the canvas first like any other.

## Working with the canvas

The canvas is the owner's design source and only the owner edits it. For an agent building an app or a screen:

1. **Follow this page and [metalio-ui.md](metalio-ui.md).** Use the shared parts (`weave.ui`, the chrome modes, soft keys, declarative settings) instead of drawing your own. The things that make a screen look like part of the system (the status bar, the title row, the keys, settings, permissions, icons) are the system's.
2. **Build only from approved artboards.** An artboard in the [inventory](#screen-inventory) marked `designed only` is a layout the owner has drawn; it is approved to build when its backlog item says so, and the owner's confirmation on the item (for example APP-STORE) is what releases it. A screen with no artboard, or a change to an artboard that is `implemented`, is not approved.
3. **Propose new screens to the controller.** Do not invent a screen and build it. Describe the screen, what it is for and which parts it uses; the controller puts it on the canvas for the owner to see first and tells you when it is approved.
4. **Respect the copy rule** ([above](#copy-rule)) in everything you propose, including labels on buttons and the empty states.
5. **Do not edit the canvas, and do not paste its HTML into the repository.** When a screen is built, the reference picture that the simulator draws (see [Reference images](metalio-ui.md#reference-images)) is the record, kept pixel-exact by tests.
