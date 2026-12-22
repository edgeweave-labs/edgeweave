# Glossary

The words the workbench, the `weave` command line and the documents use, in English with the Traditional Chinese
(zh-TW) wording next to it. **UI text, CLI help and docs follow this table.** A new word goes in here first, then in
the catalogs (`i18n/en/*.json`, `i18n/zh-TW/*.json`). `tests/test_wording.py` keeps the retired words below out of the
workbench and the CLI.

## Where things run

| English | 繁體中文 | Meaning |
|---|---|---|
| **Live** | **線上** | The Hub that real devices use (`weave hub --production`). Apps installed there keep running without the computer's workbench. Shown as the label of the home page. |
| **Simulated** | **模擬** | Runs only inside the computer. The platform has no simulated devices of its own; a plugin can bring them, and everything they show is marked with this word. |
| **Hub** | **Hub** | The program every device and app connects to. Kept in English. "Hub connected" / 「Hub 已連線」 is the status at the bottom of the sidebar. |
| **Host services** | **主機服務** | Services that run on the computer itself and have no screen (text rendering, photo folder, usage readers…). They are devices in the protocol, but are listed apart from screens. |

## Devices

| English | 繁體中文 | Meaning |
|---|---|---|
| **Device** | **裝置** | Anything that connects to the Hub and offers capabilities: a physical board or a host service (or a device that a plugin brings). |
| **My devices** | **我的裝置** | The devices that were added to this Hub. |
| **Physical device** | **實體裝置** | A real board. Opposite: *simulated device* / 模擬裝置. |
| **Simulated device** | **模擬裝置** | A board that exists only as a program (a plugin's). |
| **Engine** | **引擎** | What draws the picture of a simulated device: *Appearance* or *Real firmware*. |
| **Appearance** | **外觀** | The platform draws the pictures of apps from the model's description; the board's firmware does not run. |
| **Real firmware** | **真韌體** | The board's own firmware runs in an emulator on the computer. Not a check of radio, power use or the panel. |
| **Long press** | **長按** | Holding a button (about 0.8 s) instead of clicking it. |
| **Device not added yet** | **還沒加入的裝置** | The Hub sees it, but nobody added it yet. Has an **Add** / 「加入」 button. |
| **Add** | **加入** | Make a device one of *my devices* through the three steps: choose a model, connect, check (`docs/guides/add-a-device.md`). |
| **Pairing key** | **配對金鑰** | The secret that lets one device connect to the Hub over the network; made when a device is added by network pairing or USB. |
| **Test screen** | **測試畫面** | The small picture the Hub shows on a device and reads back, to prove the device answers. |
| **Cannot be read back** | **無法讀回** | The screen does not declare `snapshot` (an image-only screen), so the workbench shows this sentence instead of a live picture. |
| **Launcher device** | **啟動器裝置** | A device that keeps several apps and starts one of them; its **launcher** (啟動器) installs, switches and removes them. The app it starts is **In use** / 使用中. |
| **Rename** | **改名** | Changes the name shown to people; the device's own id never changes. |
| **Remove** | **移除** | Takes a device out of *my devices* together with its connection history. It can be **restored** for 30 days. |
| **Restore** | **復原** | Undo a removal. |
| **Online** | **線上** | The device is connected right now. (Also the word for *Live*; the context tells which: a device is online, a Hub is live.) |
| **Asleep** | **睡眠中** | A device that sleeps between wake-ups; shown with its **next wake** / 下次醒來. |
| **Offline** | **離線** | Not connected; shown with how long ago it was last seen. |
| **Refused** | **未接受** | The device reached the Hub, but what it declares (or one of its capabilities) does not fit the contract; shown with the reason and which side needs an update. |
| **Battery** | **電量** | Last reported charge. |
| **Interaction latency** | **互動延遲** | How long a device takes to answer one input (**tap** / 輕點, **key** / 按鍵, **swipe** / 滑動, **unlock** / 解鎖), from the input to the end of the panel refresh, split into three phases: input to drawn, drawn to the panel starting, the panel refresh. Reported with the power record; see [sleep cycle](sleep-cycle.md#power-record-and-interaction-latency). |
| **Reboot** | **重開機** | The device restarts its firmware (`weave device reboot`). Apps are *restarted* / 重新啟動, devices are *rebooted*. |
| **Boot count** | **開機序號** | The number a device gives each of its boots; it starts again at 1 after a power loss. Together with the **log epoch** (the identity of the device's log buffer, new at every boot) it is the evidence that a device really rebooted; a new boot id is not, because every connection makes one. |
| **Operations record** | **操作紀錄** | What the owner's tools (command line, workbench) did to a device, kept by the Hub (`weave device ops`). What apps do is not in it. |
| **Debug Mode** | **除錯模式** | A state of the device, switched by the owner: it stays awake, logs more and keeps the log of its key moments; it ends by itself (`weave device debug`). |
| **Diagnosis bundle** | **診斷包** | The folder `weave device diagnose` makes: what is known about a device in one place, without secrets, with a one-sentence conclusion at the top. |
| **Trial boot** | **試開機** | The first boots of a new firmware version, before the device accepts it; if it does not come up properly, the device goes back to the old version. |
| **Firmware** | **韌體** | The program on the device itself (not an app). |
| **Contract version** | **契約版本** | The number of the capability contract a Hub, a device's firmware or an app was made for. When two do not match, the text names both numbers and says which side needs an update. |
| **Model** | **型號** | The description of a kind of board: screen, buttons, sensors, pins (`boards/*.toml`). Code and the TOML format call it a *board profile*. |
| **Host rendering** | **主機算圖** | The Hub draws a scene for a screen that draws only images (no font tiers, a `max_image_bytes`) and sends the result as an image element; the device only pastes it onto its panel (`weave show`, the check of `weave device add`). |

## Apps

| English | 繁體中文 | Meaning |
|---|---|---|
| **Title** | **標題** | What people call an app: `name` in its `app.toml` (without it the app's id is shown). The id is the folder name that commands use; it is shown small next to the title. |
| **Description** | **描述** | One sentence that says what an app does: `summary` in its `app.toml`. No technical words. |
| **App** | **App** | A program made with weave that shows things on devices. One word everywhere; never "mini project", "vibe", "小專案". |
| **My apps** | **我的 App** | Apps in your workspace. |
| **Install on device** | **安裝到裝置** | Put one version of an app on one or more physical devices (the old "go live"). |
| **Update** | **更新** | Install a newer version of the app that is already installed. |
| **Roll back** | **退回上一版** | Go back to the version that was installed before. |
| **Updates when the device wakes (about 07:00)** | **裝置醒來後更新（約 07:00）** | The device is asleep; the new version arrives at its next wake. |
| **Permission class** | **權限類別** | What kind of thing an app may do (read data, control outputs, use the network…). The owner sets each to **automatic** / 自動, **ask** / 先問我 or **deny** / 不允許. |
| **Remove app** | **移除 App** | Take an app off one device or off all of them. The device keeps its last picture; to use the app there again it has to be installed again. The app's own data stays unless you ask to delete it too. (**Remove** alone is for devices.) |
| **Settings** | **設定** | The values an app lets people change without a new version (`[settings]` in `app.toml`). A setting that differs from its default is **Changed** / 已更改; **Reset to default** / 恢復預設值 takes it back. |
| **Version** | **版本** | Shown as the app's own version (`version` in `app.toml`) with the **updated** date: "v1.3 · updated 11/24". Commit message and SHA only on the detail page. |

## Model library

| English | 繁體中文 | Meaning |
|---|---|---|
| **Model library** | **型號庫** | All models: built-in ones, the ones of board packs and *my models*. |
| **Built-in** | **內建** | Ships with the platform (`boards/`: the host services and the boards of the tests). |
| **Board pack** | **板子包** | A real board's model and firmware layer, kept in a repository of its own and found through the `boards` setting. The model library shows its models as "Board pack: <folder name>", never as built-in. |
| **My models** | **我的型號** | Your own folder (`boards_dir` in `edgeweave.toml`). |
| **Draft** | **草稿** | Imported or generated, not yet tried on a physical device. Usable all the same. |
| **Verified** | **已驗證** | Tried on a physical device, nothing left to confirm. |
| **To confirm** | **待確認** | A field nobody has checked against the official document. |
| **Import** | **匯入** | Add a model file to *my models*. |
| **Generate with AI** | **用 AI 產生** | An AI reads a board's documents and saves a *draft* model with a source for every field ("one link is enough"). |
| **Revision not certain** | **版次不確定** | The hardware revision of a draft is missing, listed to confirm, or only guessed. Shown in yellow; it never blocks use. |

## Project names

Each name stands for one thing (see [architecture.md](../architecture.md)).

| English | 繁體中文 | Meaning |
|---|---|---|
| **EdgeWeave** | **EdgeWeave** | The brand and the whole project. |
| **EdgeWeave platform** | **EdgeWeave 平台** | The `edgeweave` repository: Hub, workbench, deployment, vibe mode. Its command line is `weave`. |
| **EdgeWeave SDK** | **EdgeWeave SDK** | The capability contract and the device-side runtime. Never "conversion layer" or "compatibility layer" (轉換層、相容層). |
| **BorrowLink** | **BorrowLink** | The transport protocol between devices and the Hub. |
| **Molt** | **Molt** | The OTA update and rescue library for devices. |
| **Plugin** | **外掛** | Extra capability kinds, providers and boards from another repository. |
| **Workspace** | **工作區** | The folder with your own apps, each a git repository of its own. |
| **App source** | **App 來源** | A place apps come from: the workspace, `examples/`, or a source a plugin adds. |

## Retired words

These must not appear in the workbench or in CLI output (a test checks it).

| Retired (繁中) | Use instead |
|---|---|
| 正式場、目前場地 | 線上 (Live) |
| 模擬場 | 模擬 (Simulated) |
| 小專案 | App |
| 節點、未登記的節點 | 裝置、還沒加入的裝置 |
| 真機 | 實體裝置 |
| 上線（指安裝）、上一版 | 安裝到裝置、更新、退回上一版 |
| 等它醒來換上 | 裝置醒來後更新 |
| 服務能力 | 主機服務 |

English: "production field", "mini project", "node" (for a device the user deals with), "real device", "go live" (for installing).
The protocol and the developer documents still say *node* where they describe the wire protocol.
