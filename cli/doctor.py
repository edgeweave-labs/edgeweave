"""weave doctor：環境檢查，逐項白話列出。"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _ver(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.splitlines()
        return out[0] if out else "?"
    except (OSError, subprocess.SubprocessError):
        return None


def checks():
    """回傳 [(名稱, 狀態 'ok'|'missing'|'warn', 說明, 怎麼修)]。"""
    out = []
    v = sys.version_info
    out.append(("Python", "ok" if v >= (3, 11) else "missing", "%d.%d.%d（需要 3.11 以上，因為用內建的 tomllib）" % v[:3],
                "用 /usr/bin/python3"))
    try:
        import PIL
        from PIL import features
        ft = features.check("freetype2")
        out.append(("Pillow", "ok" if ft else "missing", "Pillow %s%s" % (PIL.__version__, "" if ft else "，但沒有 freetype（畫不出字）"),
                    "裝有 freetype 的 Pillow"))
    except ImportError:
        out.append(("Pillow", "missing", "沒有安裝", "用 /usr/bin/python3（這台有 Pillow）"))
    gcc = shutil.which("gcc")
    out.append(("gcc", "ok" if gcc else "missing", (_ver(["gcc", "--version"]) or "") if gcc else "找不到 gcc", "安裝 gcc"))
    make = shutil.which("make")
    out.append(("make", "ok" if make else "missing", (_ver(["make", "--version"]) or "") if make else "找不到 make", "安裝 make"))
    try:
        from sim.raster import find_font
        f = find_font()
        out.append(("中文字型", "ok" if f else "warn",
                    "Noto Sans CJK TC（%s）" % f[0] if f else "找不到 Noto Sans CJK TC：raster.text 不會宣告，app 會退回英文標題",
                    "安裝 google-noto-sans-cjk-fonts"))
    except Exception as e:  # noqa: BLE001
        out.append(("中文字型", "warn", "檢查失敗：%s" % e, ""))
    lua = ROOT / "deps" / "lua" / "src" / "lapi.c"
    out.append(("Lua 原始碼", "ok" if lua.exists() else "missing",
                "deps/lua（Lua 5.4.8，vendored）" if lua.exists() else "deps/lua 不見了", "git checkout deps/lua"))
    bl = ROOT / "deps" / "borrowlink" / "src" / "wire.c"
    out.append(("BorrowLink", "ok" if bl.exists() else "missing",
                "deps/borrowlink（submodule）" if bl.exists() else "submodule 沒有拉下來", "git submodule update --init"))
    for rel, what in (("build/libweave_scene.so", "場景渲染器（C）"), ("build/weave-rt", "app 執行器（Lua）"),
                      ("build/libborrowlink_wire.so", "BorrowLink wire.c 交叉比對用（只有測試需要）")):
        p = ROOT / rel
        st = "ok" if p.exists() else ("warn" if "只有測試" in what else "missing")
        out.append((rel, st, "%s：%s" % (what, "已建好" if p.exists() else "還沒建"), "make"))
    gen = ROOT / "build" / "gen" / "contract_defs.py"
    src = ROOT / "contract" / "capabilities.toml"
    fresh = gen.exists() and gen.stat().st_mtime >= src.stat().st_mtime
    out.append(("契約產生檔", "ok" if fresh else "missing", "build/gen/ 是最新的" if fresh else "build/gen/ 不存在或比契約舊",
                "make gen"))
    try:
        import dbus  # noqa: F401
        import gi  # noqa: F401
        from dbus.mainloop.glib import DBusGMainLoop  # noqa: F401
        ble, ble_why = "ok", "dbus-python＋pygobject 都在（ble-bridge 用 BlueZ D-Bus）"
        ble_fix = ""
    except ImportError as e:
        ble, ble_why, ble_fix = "warn", "ble-bridge 要用的 D-Bus 套件不齊：%s" % e, "裝 dbus-python 與 pygobject（系統套件）"
    out.append(("BLE 橋接", ble, ble_why, ble_fix))
    bt = shutil.which("bluetoothctl")
    out.append(("BlueZ", "ok" if bt else "warn", ("bluetoothctl " + (_ver(["bluetoothctl", "--version"]) or "")) if bt
                else "沒有 bluetoothctl：ble-bridge 掃描與配對要用它", "裝 bluez"))
    return out
