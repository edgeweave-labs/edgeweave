"""bin/weave：唯一的操作入口（人和 agent 都用它）。輸出預設簡短，完整內容在 out/logs/；--json 給 agent。"""
import argparse
import asyncio
import json
import os
import secrets
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import contract  # noqa: E402
import plugins  # noqa: E402
from plugins import sources as plugin_sources  # noqa: E402
from cli import describe, doctor, hubfile, imaging, scaffold  # noqa: E402
from cli.report import Report, die  # noqa: E402


def ensure_built(*targets):
    missing = [t for t in targets if not (ROOT / t).exists()]
    if missing or not (ROOT / "build" / "gen" / "contract_defs.py").exists():
        r = subprocess.run(["make", "-s"] + (missing or ["gen"]), cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit("建置失敗：\n" + r.stdout + r.stderr)


def parser():
    ap = argparse.ArgumentParser(prog="weave", description="EdgeWeave 唯一的操作入口。預設只印摘要，完整輸出在 out/logs/；加 --json 給 agent。")
    ap.add_argument("--json", action="store_true", help="輸出 JSON（給 agent）")
    ap.add_argument("--hub-file", default=str(hubfile.DEFAULT), help="Hub 連線資訊檔（預設 out/hub.json）")
    common = argparse.ArgumentParser(add_help=False)          # 讓 --json 放在子指令後面也行
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="輸出 JSON（給 agent）")
    common.add_argument("--hub-file", default=argparse.SUPPRESS, help="Hub 連線資訊檔")
    sub = ap.add_subparsers(dest="cmd", required=True)
    _orig = sub.add_parser
    sub.add_parser = lambda *a, **k: _orig(*a, parents=[common], **k)

    p = sub.add_parser("demo", help="一個指令跑完整劇本：兩塊假板子＋主機服務＋示範 app，輸出 PNG 與 trace")
    p.add_argument("--out", default="out", help="輸出目錄（預設 out）")
    p.add_argument("--board", action="append", default=[], metavar="ID或路徑", help="多加一塊假板子（可重複）")
    p.add_argument("--no-host", action="store_true", help="不啟動主機服務節點（驗證 raster.text 缺席時 app 的退路）")
    p.add_argument("--app", default=None, metavar="目錄", help="跑別的 app（預設 examples/comfort）；不是 comfort 時只啟動、等畫完、讀回每個螢幕")
    p.add_argument("--photos", default=None, metavar="資料夾", help="主機服務節點的照片資料夾（photo.library，相框用；預設用主機的 EDGEWEAVE_PHOTOS_DIR）")

    p = sub.add_parser("pool", help="印出能力池（連到執行中的 Hub；或加 --demo 先跑一次劇本）")
    p.add_argument("--demo", action="store_true")

    p = sub.add_parser("hub", help="前景執行 Hub（Ctrl-C 結束）；可用 --app 同時載入 app")
    p.add_argument("--app", action="append", default=[], metavar="目錄")
    p.add_argument("--trace", default="out/trace.jsonl")
    p.add_argument("--port", type=int, default=0, help="預設 0＝自動分配")
    p.add_argument("--listen-lan", metavar="位址:port", default=None,
                   help="另外在區網位址開一個只收 HMAC 認證節點的監聽（預設關；不可以是 0.0.0.0；金鑰從 secrets 檔讀，見 docs/auth.md）")
    p.add_argument("--secrets", metavar="檔案", default=None, help="secrets 檔（預設 ~/.config/edgeweave/secrets.env；edgeweave.toml 的 secrets 可改）")
    p.add_argument("--production", action="store_true", help="正式場：只跑「已上線」的版本（從 git commit 取出），狀態存在 --state-dir，重啟後接回；上線用 weave deploy（SPEC-DEPLOY）")
    p.add_argument("--state-dir", default=None, metavar="目錄", help="正式場的狀態目錄（預設 ~/.local/state/edgeweave 或環境變數 EDGEWEAVE_STATE_DIR）")
    p.add_argument("--workspace", default=None, metavar="目錄", help="正式場：app 的工作區（每個 app 是裡面自己的 git repo；預設用 edgeweave.toml 的 workspace，見 weave config）")

    p = sub.add_parser("sim", help="前景執行一個假節點（由 boards/<id>.toml 產生）")
    p.add_argument("board", help="板子 id 或 .toml 路徑")
    p.add_argument("--name", help="節點名稱（預設用板子 id）")
    p.add_argument("--sandbox", action="store_true", help="全部用假資料回答（動作目錄、主機狀態、HA、照片、外掛的資料來源），不碰主機：給驗收、示範用")
    p.add_argument("--fixture", action="append", default=[], metavar="種類=檔案", help="外掛的能力用假資料回答（例如 vendor.thing=fixtures/x.json）：該提供者要有 source_from_fixture；不呼叫真的來源")

    p = sub.add_parser("app", help="app 相關：run、new、test")
    asub = p.add_subparsers(dest="app_cmd", required=True)
    asub.add_parser = lambda *a, **k: argparse._SubParsersAction.add_parser(asub, *a, parents=[common], **k)
    r = asub.add_parser("run", help="前景啟動 Hub 並載入這個 app（等於 weave hub --app DIR）")
    r.add_argument("dir")
    r.add_argument("--trace", default="out/trace.jsonl")
    n = asub.add_parser("new", help="從範本在工作區產生 <name>/，並做成它自己的 git repo（工作區見 weave config 的 workspace）")
    n.add_argument("name")
    n.add_argument("--dry-run", action="store_true")
    t = asub.add_parser("test", help="跑 app 自己 repo 裡 tests/ 的 unittest（平台設好匯入路徑與 EDGEWEAVE_ROOT）")
    t.add_argument("app", help="app 名稱（工作區或範例）或 app 資料夾路徑")
    t.add_argument("unittest_args", nargs=argparse.REMAINDER, help="其餘的參數交給 unittest（例如 -k 名稱、-v）")

    p = sub.add_parser("config", help="看目前生效的設定與來源；config set <key> <值…> 寫回 edgeweave.toml；config unset <key> 還原預設")
    csub = p.add_subparsers(dest="config_cmd")
    csub.add_parser = lambda *a, **k: argparse._SubParsersAction.add_parser(csub, *a, parents=[common], **k)
    c = csub.add_parser("set", help="寫一個設定（plugins 可以給多個路徑）；檔案裡其他內容保留")
    c.add_argument("key")
    c.add_argument("values", nargs="+")
    c = csub.add_parser("unset", help="從設定檔拿掉一個設定，回到預設")
    c.add_argument("key")

    p = sub.add_parser("press", help="模擬按下節點上的按鈕")
    p.add_argument("node")
    p.add_argument("button", help="按鈕的能力 id 或標籤（例如 boot）")

    p = sub.add_parser("set", help="設定節點上某個能力的值（感測值、觸控事件）")
    p.add_argument("node")
    p.add_argument("cap", help="能力 id（例如 temp）")
    p.add_argument("value", help="數字，或 JSON（觸控事件）")

    p = sub.add_parser("shot", help="讀回節點螢幕的 framebuffer，存成 PNG（附身分證據）")
    p.add_argument("node")
    p.add_argument("-o", "--output", default=None)
    p.add_argument("--cap", default=None, help="螢幕的能力 id（一個節點有多個螢幕時用）")

    p = sub.add_parser("mock", help="不跑 app、不開 Hub：用某塊板子的規格驗證並渲染一個場景檔（設計確認用）")
    p.add_argument("board")
    p.add_argument("scene", help="場景 JSON 檔；mask 的 bits 用 bits_hex 或 bits_b64 欄位")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--cap", default=None)

    p = sub.add_parser("ui", help="網頁工作台：看每台裝置的畫面、按它、看小專案和除錯。沒有 Hub 就自己起一個，有就接上去")
    p.add_argument("--host", default="127.0.0.1", help="聽哪個位址（預設 127.0.0.1；沒有登入，不要放到公開網路）")
    p.add_argument("--port", type=int, default=0, help="預設 0＝自動分配")
    p.add_argument("--allow-host", action="append", default=[], metavar="名稱", help="除了 IP 位址之外，允許用這個名稱開（Host 標頭）")
    p.add_argument("--app", action="append", default=None, metavar="名稱", help="自己起 Hub 時要啟動的小專案（預設 comfort；可重複）")
    p.add_argument("--no-app", action="store_true", help="自己起 Hub 時不啟動任何小專案")
    p.add_argument("--no-watch", action="store_true", help="不要預設開「存檔就重跑」")
    p.add_argument("--no-seed", action="store_true", help="不要灌示範用的溫濕度")
    p.add_argument("--empty", action="store_true", help="自己起 Hub 時不要預設的假板子")
    p.add_argument("--no-vibe", action="store_true", help="不要掛上「說一句話做出功能」（vibe）")

    sub.add_parser("doctor", help="檢查環境（Python、Pillow、gcc、中文字型、Lua、.so）")
    sub.add_parser("plugins", help="列出載入的外掛、被拒絕的外掛（和原因）、app 與板子的來源")
    p = sub.add_parser("ble-bridge", help="Host 端的 BLE 橋：把 BorrowLink GATT 節點接到 Hub（只轉框，不跑 session）")
    p.add_argument("device", help="裝置的藍牙位址（AA:BB:CC:DD:EE:FF；要先配對好）")
    p.add_argument("--scan-seconds", type=int, default=30, help="等廣播出現最多幾秒")
    p.add_argument("--forever", action="store_true", help="常駐：斷線就回頭等廣播再連（Hub 每輪斷線不影響 GATT）")
    p.add_argument("--hub-addr", default=None, metavar="HOST:PORT", help="Hub 的區網 HMAC 監聽（預設讀 hub 連線檔的 lan_host／lan_port）")
    p.add_argument("--write-mode", choices=("request", "command"), default="request",
                   help="Host→節點的寫入方式：request（預設，Write With Response，節點塞車時重送）；command（舊的 write-without-response，沒有流量控制）")
    from vibe import cli as vibe_cli
    vibe_cli.add_parser(sub, common)
    from cli import device as _device
    _device.add_parser(sub)                  # weave device build／doctor／ports／backup／flash／restore（SPEC-P3）
    from cli import mydevices as _mydevices
    _mydevices.extend(sub.choices["device"])     # weave device list／show／rename／remove／restore（我的裝置，cli/mydevices.py）
    from cli import deploy as _deploy
    _deploy.add_parser(sub)                  # weave deploy：小專案上線到正式場（SPEC-DEPLOY）
    from cli import boards as _boards
    _boards.add_parser(sub)                  # weave board list／validate／import／verify：型號庫（板子設定檔）
    from cli import fetch as _fetch
    _fetch.add_parser(sub)                   # weave fetch：抓網路圖片進 apps/<app>/assets/
    from cli import icon as _icon
    _icon.add_parser(sub)                    # weave icon：真圖縮成 16x16 1-bit hex
    from cli import image as _image
    _image.add_parser(sub)                   # weave image：照片轉成螢幕的 image 元素（縮放、裁切、實拍色抖動）
    return ap


# ---------------------------------------------------------------- 各指令

def cmd_doctor(a):
    rep = Report("doctor", a.json)
    items = doctor.checks()
    label = {"ok": "[好]", "warn": "[注意]", "missing": "[缺]"}
    for name, st, text, fix in items:
        line = "%s %s：%s" % (label[st], name, text)
        if st != "ok" and fix:
            line += "  → " + fix
        rep.say(line)
        if st == "missing":
            rep.ok = False
    rep.data["checks"] = [{"name": n, "status": s, "detail": t, "fix": f} for n, s, t, f in items]
    rep.say("環境正常" if rep.ok else "環境有缺項，先照 → 後面的說明處理（建置產物缺的話直接跑 make）")
    return rep.finish()


def cmd_plugins(a):
    import plugins
    from plugins import sources
    rep = Report("plugins", a.json)
    try:
        d = plugins.discover()
    except plugins.PluginError as e:
        return die(str(e), a.json, 1)
    for p in d.loaded:
        rep.say("外掛 %s %s（%s）：能力 %s；板子 %s" % (p.id, p.version, p.root, "、".join(sorted(p.fragment["capabilities"])) or "無", "、".join(p.board_ids()) or "無"))
    for r in d.rejected:
        rep.say("拒絕載入 %s（%s）：%s" % (r["id"] or "?", r["path"], r["reason"]))
    if not d.loaded and not d.rejected:
        rep.say("沒有設定外掛（edgeweave.toml 的 plugins 或環境變數 EDGEWEAVE_PLUGINS）；本體照常運作。")
    for s in sources.app_sources():
        rep.say("app 來源 %s：%s（%d 個）" % (s.label, s.dir, len(s.app_dirs())))
    rep.data.update(loaded=[p.describe() for p in d.loaded], rejected=d.rejected,
                    app_sources=[dict(s.describe(), dir=str(s.dir)) for s in sources.app_sources()])
    return rep.finish()


def cmd_config(a):
    rep = Report("config", a.json)
    cmd = getattr(a, "config_cmd", None)
    try:
        if cmd == "set":
            path = plugins.set_setting(a.key, a.values)
            rep.say("已寫入 %s：%s" % (path, a.key))
        elif cmd == "unset":
            had = plugins.unset_setting(a.key)
            rep.say("已從 %s 拿掉 %s（回到預設）" % (plugins.config_path(), a.key) if had else "%s 本來就不在 %s 裡" % (a.key, plugins.config_path()))
        rep.say("設定檔：%s%s" % (plugins.config_path(), "" if plugins.config_path().exists() else "（還沒有；weave config set 會建立）"))
        rows = plugins.effective_settings()
    except plugins.PluginError as e:
        return die(str(e), a.json, 2)
    for r in rows:
        value = "、".join(r["value"]) or "（沒有）" if isinstance(r["value"], list) else r["value"]
        rep.say("%-12s %s    [來源：%s]" % (r["key"], value, r["source"]))
    rep.data.update(config_file=str(plugins.config_path()), settings=rows)
    return rep.finish()


def cmd_app_test(a):
    from cli import app_test
    return app_test.run(a, die, Report)


def cmd_app_new(a):
    try:
        d, files = scaffold.create(a.name, dry_run=a.dry_run)
    except ValueError as e:
        return die(str(e), a.json, 2)
    rep = Report("app-new", a.json)
    rel = str(d)
    rep.say(("（試跑，沒有寫檔）會建立 " if a.dry_run else "已建立 ") + rel + "/：" + "、".join(files) + "（工作區；git repo）")
    if not a.dry_run:
        rep.say("它是自己的 git repo（已有第一個 commit）；改完 git commit，上線的版本就是它的 commit。")
        rep.say("下一步：寫好 %s/main.lua，再 `bin/weave app run %s`，另開終端機 `bin/weave sim <board>`。" % (rel, rel))
    rep.data.update(dir=rel, files=files, dry_run=a.dry_run)
    return rep.finish()


def cmd_mock(a):
    ensure_built("build/libweave_scene.so")
    from scene.binding import lib
    from sim.node import load_board
    rep = Report("mock", a.json)
    try:
        board = load_board(a.board)
    except (FileNotFoundError, ValueError) as e:
        return die(str(e), a.json)
    caps = [c for c in board["capability"] if c["kind"] == "display.scene" and (a.cap in (None, c["id"]))]
    if not caps:
        return die("板子 %s 沒有螢幕%s" % (board["id"], "（或沒有 id＝%s 的）" % a.cap if a.cap else ""), a.json)
    cdef = contract.load()["capabilities"]["display.scene"]
    spec = contract.checker().fields(cdef["spec"], caps[0]["spec"], "spec")
    try:
        raw = json.loads(Path(a.scene).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return die("讀不到場景檔 %s：%s" % (a.scene, e), a.json)
    import base64
    for el in raw.get("elements", []) if isinstance(raw, dict) else []:
        if isinstance(el, dict):
            if "raster_text" in el:         # 設計稿的捷徑：{"kind":"mask","raster_text":"中文","px":16,"x":..,"y":..,"color":..}
                from sim.raster import RasterError, RasterText
                try:
                    r = RasterText().render(el.pop("raster_text"), int(el.pop("px", 16)), int(el.pop("max_width", spec["width"])))
                except RasterError as e:
                    return die("raster_text 失敗：%s" % e, a.json)
                el.update(kind="mask", w=r["w"], h=r["h"], bits=r["bits"])
                if "right" in el:           # 靠右對齊：右緣的 x 座標
                    el["x"] = el.pop("right") - r["w"]
            elif "bits_hex" in el:
                el["bits"] = bytes.fromhex(el.pop("bits_hex"))
            elif "bits_b64" in el:
                el["bits"] = base64.b64decode(el.pop("bits_b64"))
    try:
        scene = contract.checker().check("Scene", raw)
    except ValueError as e:
        rep.fail("場景不合契約：%s" % e)
        rep.data["error"] = str(e)
        return rep.finish()
    r, fb = lib().render(spec, scene)
    rep.data.update(board=board["id"], cap=caps[0]["id"], width=spec["width"], height=spec["height"])
    if not r.ok:
        rep.fail("場景被拒絕：%s" % r.message)
        rep.data.update(rejected={"element": r.element, "rule": r.code, "message": r.message})
        return rep.finish()
    imaging.save_png(a.output, spec["width"], spec["height"], spec["palette"], fb)
    rep.say("已畫出 %s（%d×%d，板子 %s 的規格）；場景通過驗證，用到的顏色：%s" % (
        a.output, spec["width"], spec["height"], board["id"], "、".join(imaging.colors_used(spec["palette"], fb))))
    rep.say("注意：這張只是設計確認用的預覽，沒有經過 Hub、也不是節點讀回來的畫面，不能當驗收證據。")
    rep.data.update(png=a.output, sha256=imaging.sha256(fb), evidence="mock（不是節點讀回的）")
    return rep.finish()


async def _hub_main(apps, trace_path, port, as_json):
    from hub.apphost import AppError, AppHost
    from hub.hub import Hub
    from hub.trace import Trace
    token = secrets.token_hex(16)
    trace = Trace(trace_path)
    lan_kw = {}
    if a_lan["listen"]:                           # 區網監聽（預設關）：docs/auth.md
        from hub import auth as hub_auth
        host, _, lport = a_lan["listen"].rpartition(":")
        hub_auth.check_listen(host, {"x": b""})          # 先擋「所有介面」，再讀 secrets 檔
        keys = hub_auth.keys_from_env(hub_auth.load_env(a_lan["secrets"]))
        lan_kw = {"keys": keys, "lan_listen": (host, int(lport or 0))}
    from hub.nightwash import NightWash
    hub = Hub(token, trace=trace, port=port, night_wash=NightWash.from_env(), **lan_kw)      # 每天夜間對支援局部刷新的螢幕洗白一次（hub/nightwash.py）
    await hub.start()
    if hub.lan_port:
        print("區網監聽：%s:%d（只收有金鑰的節點，HMAC 認證；不加密，見 docs/auth.md）" % (hub.lan[0], hub.lan_port), flush=True)
    from hub.control import HubControl            # 讓 weave ui（工作台）接上來之後也能管這些 app
    control = HubControl(hub, plugin_sources.app_sources())
    info = {"host": "127.0.0.1", "port": hub.port, "token": token, "pid": os.getpid()}
    if hub.lan_port:
        info.update(lan_host=hub.lan[0], lan_port=hub.lan_port)   # ble-bridge 要接這個（實體節點走 HMAC，不收 token）
    hubfile.write(info, a_hubfile[0])
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    hosts = []
    try:
        print("Hub 在 127.0.0.1:%d 執行（連線資訊 %s，trace %s）。Ctrl-C 結束。" % (hub.port, a_hubfile[0], trace_path), flush=True)
        print("接下來可以：bin/weave sim <board>、bin/weave pool、bin/weave press/set/shot。", flush=True)
        for d in apps:
            try:
                host = AppHost(hub, d)
            except AppError as e:
                print("app %s 載入失敗：%s" % (d, e), flush=True)
                continue
            host.start_when_ready()
            control.adopt(host.spec["id"], host)
            hosts.append(host)
            print("app %s 已載入：所有必要的能力都出現在能力池後才會啟動（目前缺的話，請用 `bin/weave sim <board>` 補上）。"
                  % host.spec["id"], flush=True)
        await stop.wait()
    finally:
        await control.shutdown()
        for h in hosts:
            await h.stop()
        await hub.stop()
        trace.close()
        hubfile.remove(a_hubfile[0])
    return 0


a_hubfile = [hubfile.DEFAULT]
a_lan = {"listen": None, "secrets": None}


def cmd_hub(a, apps=None, trace=None):
    ensure_built("build/libweave_scene.so", "build/weave-rt")
    if getattr(a, "production", False):
        from cli import deploy as _deploy
        return _deploy.serve(a, die)
    apps = apps if apps is not None else a.app
    a_lan.update(listen=getattr(a, "listen_lan", None), secrets=getattr(a, "secrets", None))
    try:
        return asyncio.run(_hub_main(apps, trace or a.trace, a.port if hasattr(a, "port") else 0, a.json))
    except (ValueError, ConnectionError) as e:        # 區網監聽的條件不合（位址、金鑰、secrets 檔）：講清楚，不丟 traceback
        return die(str(e), a.json, 1)


def cmd_app_run(a):
    return cmd_hub(a, apps=[a.dir], trace=a.trace)


def cmd_sim(a):
    ensure_built("build/libweave_scene.so")
    from sim.node import SimNode
    try:
        info = hubfile.read(a.hub_file)
    except hubfile.NoHub as e:
        return die(str(e), a.json, 1)

    async def go():
        from plugins import registry
        registry.load_providers()
        sources = {}
        for item in a.fixture:
            kind, _, path = item.partition("=")
            cls = registry.get(kind)
            if cls is None or not hasattr(cls, "source_from_fixture"):
                raise SystemExit("--fixture %s：沒有這個能力，或它的提供者不吃假資料檔" % item)
            sources[kind] = cls.source_from_fixture(path)
        n = SimNode(a.board, a.name, info["token"], sources=sources, sandbox=a.sandbox)
        await n.connect(info["host"], info["port"])
        print("節點 %s 已連上 Hub（node_id 0x%016x，boot_id %s），提供：%s。Ctrl-C 結束。" % (
            n.name, n.client.node_id, n.client.boot_id, "、".join(c["id"] + "(" + c["kind"] + ")" for c in n.caps)), flush=True)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        closed = asyncio.ensure_future(n.wait_closed())
        waiter = asyncio.ensure_future(stop.wait())
        await asyncio.wait([closed, waiter], return_when=asyncio.FIRST_COMPLETED)
        if closed.done():
            print("Hub 結束了連線。", flush=True)
        await n.close()
        return 0
    try:
        return asyncio.run(go())
    except (ConnectionError, OSError, ValueError, FileNotFoundError) as e:
        return die("節點連不上或板子描述有問題：%s" % e, a.json, 1)


async def _with_tool(a, fn):
    info = hubfile.read(a.hub_file)
    c = await hubfile.tool_client(info)
    try:
        return await fn(c)
    finally:
        await c.close()


def _find(c, ref):
    n = c.find_node(ref)
    if n is None:
        names = "、".join(x["name"] for x in c.directory["nodes"]) or "（沒有節點）"
        raise LookupError("能力池裡沒有節點「%s」。現在有：%s" % (ref, names))
    return n


def cmd_pool(a):
    rep = Report("pool", a.json)
    if a.demo:
        from cli import demo
        res = asyncio.run(demo.run(ROOT / "out", report=None))
        # demo 結束時 Hub 已關閉；這裡印的是劇本結束前、Hub 內的能力池
        rep.say("（--demo：剛跑完一次劇本，下面是劇本結束前的能力池）")
        for l in describe.pool_lines(res["directory"]):
            rep.say(l)
        rep.data["directory"] = res["directory"]
        rep.ok = res["ok"]
        return rep.finish()

    async def fn(c):
        return c.directory
    try:
        d = asyncio.run(_with_tool(a, fn))
    except hubfile.NoHub as e:
        return die(str(e), a.json, 1)
    lines = describe.pool_lines(d)
    rep.say(lines[0])
    for l in lines[1:]:
        rep.say(l) if len(lines) <= 30 else rep.detail(l)
    if len(lines) > 30:
        rep.say("（太長，其餘在完整輸出裡）")
    rep.data["directory"] = d
    return rep.finish()


def cmd_press(a):
    rep = Report("press", a.json)

    async def fn(c):
        n = _find(c, a.node)
        btn = [x for x in n["caps"] if x["kind"] == "input.button" and
               (x["id"] == a.button or x["spec"]["label"].lower() == a.button.lower())]
        if not btn:
            have = "、".join("%s（%s）" % (x["id"], x["spec"]["label"]) for x in n["caps"] if x["kind"] == "input.button") or "沒有按鈕"
            raise LookupError("節點 %s 沒有按鈕「%s」。有：%s" % (n["name"], a.button, have))
        r = await c.rpc(n["node_id"], "sim", "inject", {"cap": btn[0]["id"], "value": "click"})
        return n, btn[0], r
    try:
        n, b, r = asyncio.run(_with_tool(a, fn))
    except (hubfile.NoHub, LookupError) as e:
        return die(str(e), a.json, 1)
    except Exception as e:  # noqa: BLE001
        return die("%s: %s" % (type(e).__name__, e), a.json, 1)
    if r.get("ok"):
        rep.say("已在 %s 按下 %s（down、up、click 三個事件）" % (n["name"], b["spec"]["label"]))
    else:
        rep.fail("注入失敗：%s" % r.get("error"))
    rep.data.update(node=n["name"], cap=b["id"], result=r)
    return rep.finish()


def cmd_set(a):
    rep = Report("set", a.json)
    try:
        value = json.loads(a.value)
    except ValueError:
        value = a.value

    async def fn(c):
        n = _find(c, a.node)
        r = await c.rpc(n["node_id"], "sim", "inject", {"cap": a.cap, "value": value})
        return n, r
    try:
        n, r = asyncio.run(_with_tool(a, fn))
    except (hubfile.NoHub, LookupError) as e:
        return die(str(e), a.json, 1)
    except Exception as e:  # noqa: BLE001
        return die("%s: %s" % (type(e).__name__, e), a.json, 1)
    if r.get("ok"):
        rep.say("已把 %s 的 %s 設為 %s" % (n["name"], a.cap, a.value))
    else:
        rep.fail("設定失敗：%s" % r.get("error"))
    rep.data.update(node=n["name"], cap=a.cap, value=value, result=r)
    return rep.finish()


def cmd_shot(a):
    rep = Report("shot", a.json)

    async def fn(c):
        n = _find(c, a.node)
        scr = [x for x in n["caps"] if x["kind"] == "display.scene" and a.cap in (None, x["id"])]
        if not scr:
            raise LookupError("節點 %s 沒有螢幕%s" % (n["name"], "（id＝%s）" % a.cap if a.cap else ""))
        if len(scr) > 1:
            raise LookupError("節點 %s 有多個螢幕（%s），請用 --cap 指定" % (n["name"], "、".join(x["id"] for x in scr)))
        return n, scr[0], await c.rpc(n["node_id"], scr[0]["id"], "snapshot", {})
    try:
        n, cap, s = asyncio.run(_with_tool(a, fn))
    except (hubfile.NoHub, LookupError) as e:
        return die(str(e), a.json, 1)
    except Exception as e:  # noqa: BLE001
        return die("%s: %s" % (type(e).__name__, e), a.json, 1)
    out = a.output or str(ROOT / "out" / ("%s.png" % n["name"]))
    imaging.save_png(out, s["width"], s["height"], s["palette"], s["pixels"])
    ok_hash = imaging.sha256(s["pixels"]) == s["sha256"]
    ident = {"node": n["name"], "node_id": "0x%016x" % s["node_id"], "boot_id": s["boot_id"],
             "directory_boot_id": n["boot_id"], "sha256": s["sha256"], "sha256_verified": ok_hash,
             "width": s["width"], "height": s["height"], "png": out, "source": "節點即時讀回（display.scene.snapshot）"}
    if s["boot_id"] != n["boot_id"] or s["node_id"] != n["node_id"]:
        rep.fail("身分對不上：節點回覆的 node_id／boot_id 和能力池裡的不同，這張圖不能當證據")
    if not ok_hash:
        rep.fail("sha256 對不上：回傳的像素和節點自報的雜湊不同")
    rep.say("已存 %s（%d×%d）" % (out, s["width"], s["height"]))
    rep.say("證據：節點 %s、node_id %s、開機編號 %s、像素 sha256 %s…" % (n["name"], ident["node_id"], s["boot_id"], s["sha256"][:16]))
    rep.data.update(ident)
    return rep.finish()


def cmd_demo(a):
    ensure_built("build/libweave_scene.so", "build/weave-rt")
    from cli import demo
    rep = Report("demo", a.json)
    out_dir = Path(a.out)
    res = asyncio.run(asyncio.wait_for(demo.run(out_dir, extra_boards=a.board, with_host=not a.no_host,
                                                                  app_dir=a.app, photos_dir=a.photos), demo.DEMO_TIMEOUT + 10))
    rep.say(("demo 完成" if res["ok"] else "demo 失敗") + "（%.1f 秒）：節點 %s；app %s" % (res["seconds"], "、".join(res["nodes"]), res.get("app", "comfort")))
    for name, s in res["screens"].items():
        rej = "；被螢幕拒絕：" + s["rejected"][0] if s["rejected"] else ""
        rep.say("  %s：%s（%d×%d，顏色 %s，sha256 %s…，按鈕後換頁：%s）%s" % (
            name, s["png"], s["width"], s["height"], "/".join(s["colors"]), s["sha256"][:12],
            "是" if s["page_changed"] else "否", rej))
    rep.say("  trace：%s（%d 筆）" % (res["trace"], res["trace_events"]))
    for p in res["problems"]:
        rep.fail("  問題：" + p)
    for s in res["steps"]:
        rep.detail("步驟：" + s)
    rep.data.update(res)
    return rep.finish()


def cmd_ui(a):
    ensure_built("build/libweave_scene.so", "build/weave-rt")
    from workbench import session
    apps = [] if a.no_app else (a.app or ["comfort"])
    return asyncio.run(session.run(host=a.host, port=a.port, hub_file=a.hub_file, apps=apps, watch=not a.no_watch,
                                   seed=not a.no_seed, defaults=not a.empty, allow_hosts=a.allow_host, vibe=not a.no_vibe,
                                   say=lambda m: print(m, flush=True)))


def cmd_ble_bridge(a):
    from link import ble_bridge
    args = [a.device, "--scan-seconds", str(a.scan_seconds)] + (["--forever"] if a.forever else [])
    if a.hub_addr:
        args += ["--hub-addr", a.hub_addr]
    args += ["--write-mode", a.write_mode]
    if getattr(a, "hub_file", None):
        args += ["--hub-file", a.hub_file]
    return ble_bridge.main(args)


def cmd_vibe(a):
    from vibe import cli as vibe_cli
    return vibe_cli.run(a)


def main(argv=None):
    a = parser().parse_args(argv)
    a_hubfile[0] = a.hub_file
    try:
        if a.cmd == "device":
            from cli import mydevices
            if a.dev_cmd in mydevices.VERBS:
                return mydevices.run(a, die, Report)
            from cli import device
            return device.run(a)
        if a.cmd == "board":
            from cli import boards as _boards
            return _boards.run(a)
        if a.cmd == "icon":
            from cli import icon as _icon
            return _icon.run(a)
        if a.cmd == "image":
            from cli import image as _image
            return _image.run(a, die, Report)
        if a.cmd == "fetch":
            from cli import fetch as _fetch
            return _fetch.run(a)
        if a.cmd == "deploy":
            from cli import deploy as _deploy
            return _deploy.run(a, die, Report)
        if a.cmd == "app":
            return {"run": cmd_app_run, "new": cmd_app_new, "test": cmd_app_test}[a.app_cmd](a)
        return {"demo": cmd_demo, "pool": cmd_pool, "hub": cmd_hub, "sim": cmd_sim, "press": cmd_press, "set": cmd_set,
                "shot": cmd_shot, "mock": cmd_mock, "doctor": cmd_doctor, "ui": cmd_ui, "vibe": cmd_vibe,
                "ble-bridge": cmd_ble_bridge, "plugins": cmd_plugins, "config": cmd_config}[a.cmd](a)
    except KeyboardInterrupt:
        return 130
