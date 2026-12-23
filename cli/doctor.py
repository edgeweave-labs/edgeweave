"""weave doctor：環境檢查，逐項白話列出。"""
import shutil
import subprocess
import sys
from pathlib import Path

from cli.lang import T

ROOT = Path(__file__).resolve().parent.parent
from sdk_path import SDK_ROOT  # noqa: E402


def _ver(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.splitlines()
        return out[0] if out else "?"
    except (OSError, subprocess.SubprocessError):
        return None


def platform_lines(p):
    """hub/platformid.py's answer in words (also `weave --version`)."""
    dirty = T("cli.doc.platform_dirty") if p["dirty"] else ""
    sdk = p["sdk"][:12] + (T("cli.doc.sdk_other", commit=p["sdk_checkout"][:12]) if p["sdk_checkout"] else "")
    return ["EdgeWeave %s%s" % (p["describe"], dirty), "SDK %s" % sdk, "contract_version %s" % p["contract_version"]]


def checks():
    """回傳 [(名稱, 狀態 'ok'|'missing'|'warn', 說明, 怎麼修)]。"""
    out = []
    from hub import platformid
    out.append((T("cli.doc.platform"), "ok", ", ".join(platform_lines(platformid.identity())), ""))
    v = sys.version_info
    out.append(("Python", "ok" if v >= (3, 13) else "missing", T("cli.doc.python", v="%d.%d.%d" % v[:3]),
                T("cli.doc.python_fix")))
    try:
        import PIL
        from PIL import features
        ft = features.check("freetype2")
        out.append(("Pillow", "ok" if ft else "missing", "Pillow %s%s" % (PIL.__version__, "" if ft else T("cli.doc.pillow_nofreetype")),
                    T("cli.doc.pillow_fix")))
    except ImportError:
        out.append(("Pillow", "missing", T("cli.doc.pillow_missing"), T("cli.doc.pillow_missing_fix")))
    gcc = shutil.which("gcc")
    out.append(("gcc", "ok" if gcc else "missing", (_ver(["gcc", "--version"]) or "") if gcc else T("cli.doc.not_found", tool="gcc"), T("cli.doc.install", tool="gcc")))
    make = shutil.which("make")
    out.append(("make", "ok" if make else "missing", (_ver(["make", "--version"]) or "") if make else T("cli.doc.not_found", tool="make"), T("cli.doc.install", tool="make")))
    try:
        from hostnode.raster import find_font
        f = find_font()
        out.append((T("cli.doc.font"), "ok" if f else "warn",
                    T("cli.doc.font_ok", path=f[0]) if f else T("cli.doc.font_missing"),
                    T("cli.doc.font_fix")))
    except Exception as e:  # noqa: BLE001
        out.append((T("cli.doc.font"), "warn", T("cli.doc.font_err", err=e), ""))
    lua = SDK_ROOT / "deps" / "lua" / "src" / "lapi.c"
    out.append((T("cli.doc.lua"), "ok" if lua.exists() else "missing",
                T("cli.doc.lua_ok") if lua.exists() else T("cli.doc.lua_gone"), "git submodule update --init --recursive"))
    bl = SDK_ROOT / "deps" / "borrowlink" / "src" / "wire.c"
    out.append(("BorrowLink", "ok" if bl.exists() else "missing",
                T("cli.doc.bl_ok") if bl.exists() else T("cli.doc.bl_gone"), "git submodule update --init --recursive"))
    for rel, what, test_only in (("build/libweave_scene.so", T("cli.doc.scene"), False), ("build/weave-rt", T("cli.doc.rt"), False),
                                 ("build/libborrowlink_wire.so", T("cli.doc.wire"), True)):
        p = ROOT / rel
        st = "ok" if p.exists() else ("warn" if test_only else "missing")
        out.append((rel, st, "%s: %s" % (what, T("cli.doc.built") if p.exists() else T("cli.doc.not_built")), "make"))
    gen = ROOT / "build" / "gen" / "contract_defs.py"
    src = SDK_ROOT / "contract" / "capabilities.toml"
    fresh = gen.exists() and gen.stat().st_mtime >= src.stat().st_mtime
    out.append((T("cli.doc.contract"), "ok" if fresh else "missing", T("cli.doc.gen_fresh") if fresh else T("cli.doc.gen_stale"),
                "make gen"))
    try:
        import dbus  # noqa: F401
        import gi  # noqa: F401
        from dbus.mainloop.glib import DBusGMainLoop  # noqa: F401
        ble, ble_why = "ok", T("cli.doc.ble_ok")
        ble_fix = ""
    except ImportError as e:
        ble, ble_why, ble_fix = "warn", T("cli.doc.ble_missing", err=e), T("cli.doc.ble_fix")
    out.append((T("cli.doc.ble"), ble, ble_why, ble_fix))
    bt = shutil.which("bluetoothctl")
    out.append(("BlueZ", "ok" if bt else "warn", ("bluetoothctl " + (_ver(["bluetoothctl", "--version"]) or "")) if bt
                else T("cli.doc.bt_missing"), T("cli.doc.bt_fix")))
    try:
        from vibe import agent as vibe_agent, config as vibe_config
        for cmd, found in vibe_agent.preflight(vibe_config.load()):
            # A vibe agent is only needed for "say one sentence to build an app": the workbench opens without it
            # (that part is simply not mounted), so a missing one is optional, never a gap.
            out.append((cmd, "ok" if found else "optional", found or T("cli.doc.not_found", tool=cmd),
                        T("cli.doc.vibe_agent_fix", tool=cmd)))
    except Exception as e:  # noqa: BLE001
        out.append(("vibe", "warn", T("cli.doc.vibe_cfg_bad", err=e), T("cli.doc.vibe_cfg_fix")))
    return out
