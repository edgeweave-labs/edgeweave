"""weave-rt 的「拆分前對照輸出」情境。

make_golden.py 用拆分前的 build/weave-rt 錄下每個情境的 stdout（*.out）；tests/test_runtime_core.py 用現在的 binary 重跑，
輸出必須逐行相同（SPEC：Linux 的 weave-rt 行為完全不變）。三個情境全用 --virtual-clock，輸出不受真實時間影響。
"""
import subprocess
import tempfile
from pathlib import Path

from contract import cbor
from scene.binding import lib as scene_lib

ROOT = Path(__file__).resolve().parents[3]
SPEC = {"width": 200, "height": 200, "palette": ["white", "black", "red", "yellow"],
        "font_tiers": ["small", "medium", "large"], "max_elements": 40, "max_mask_bytes": 5000,
        "refresh": "slow", "sleepy": False}


def _cap(handle, kind, cid="c", spec=None, data=(), methods=None):
    return {"handle": handle, "node": "n", "id": cid, "kind": kind, "spec": spec or {}, "data": list(data),
            "methods": methods or {}}


def _line(msg):
    return cbor.dumps(msg).hex().encode() + b"\n"


def _init(metrics, needs=None, settings=None):
    return {"op": "init", "app": "t", "needs": needs or {}, "metrics": metrics, "settings": settings or {}}


SLEEP_APP = '''local weave = require "weave"
local t = weave.need("t")
weave.log("start", tostring(weave.now()))
local n = 0
weave.every(10, function() n = n + 1 weave.log("every", n, tostring(weave.now())) end)
t:on("value", function(v) weave.log("got", tostring(v), tostring(weave.now())) end)
weave.sleep(25)
weave.log("woke", tostring(weave.now()))
'''

REQUIRE_APP = '''local weave = require "weave"
local a = require "ui.keys"
weave.log("hello", a.hello(), tostring(require "ui.keys" == a))
local ok, err = pcall(require, "missing.mod")
weave.log("missing", tostring(ok), tostring(err))
local ok2, err2 = pcall(require, "bad.name!")
weave.log("badname", tostring(ok2), tostring(err2))
local ok3, err3 = pcall(require, "cyc1")
weave.log("cyc", tostring(ok3), tostring(err3))
error("boom")
'''
REQUIRE_FILES = {
    "ui/keys.lua": 'local M = {} function M.hello() return "hi" end return M',
    "cyc1.lua": 'return require("cyc2")',
    "cyc2.lua": 'return require("cyc1")',
}


def scenarios(metrics):
    """名稱 → (main.lua 文字, 其他檔案, [送進去的訊息])"""
    layout_main = (Path(__file__).parent / "layout_demo_main.lua").read_text(encoding="utf-8")   # 拆分前 apps/layout-demo/main.lua 的凍結副本（範例本身會演進）
    screen = _cap(1, "display.scene", cid="screen", spec=SPEC, methods={"show": ["scene"]})
    layout_needs = {"screen": {"count": "all", "optional": False, "caps": [screen]},
                    "text": {"count": "one", "optional": True, "caps": []},
                    "photos": {"count": "one", "optional": True, "caps": []}}
    sensor = _cap(1, "sense.temperature", cid="temp", data=["value"])
    sleep_needs = {"t": {"count": "one", "optional": False, "caps": [sensor]}}
    return {
        "layout_demo": (layout_main, {}, [
            _init(metrics, layout_needs, {"layout": "card_grid"}),
            {"op": "reply", "id": 1, "ok": True, "result": {"ok": True}},
            {"op": "data", "handle": 1, "name": "value", "value": 1.5},
            {"op": "data", "handle": 1, "name": "value", "value": 2.5},
            {"op": "quit"}]),
        "sleep_virtual": (SLEEP_APP, {}, [
            _init(metrics, sleep_needs),
            {"op": "data", "handle": 1, "name": "value", "value": 1.5},
            {"op": "advance", "seconds": 12},
            {"op": "data", "handle": 1, "name": "value", "value": 2.5},
            {"op": "advance", "seconds": 30},
            {"op": "lost", "handle": 1},
            {"op": "found", "handle": 1},
            {"op": "quit"}]),
        "require_modules": (REQUIRE_APP, REQUIRE_FILES, [_init(metrics), {"op": "quit"}]),
    }


def run(name, binary, extra_args=()):
    """用 binary 跑一個情境，回傳 stdout 位元組。"""
    main, files, msgs = scenarios(scene_lib().all_metrics())[name]
    with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
        app = Path(tmp) / "app"
        app.mkdir()
        (app / "main.lua").write_text(main, encoding="utf-8")
        for rel, body in files.items():
            f = app / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(body, encoding="utf-8")
        r = subprocess.run([str(binary), str(app / "main.lua"), "--virtual-clock", *extra_args],
                           input=b"".join(_line(m) for m in msgs), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        assert r.returncode == 0, (r.returncode, r.stderr)
        return r.stdout


def decode(out):
    """stdout 的每一行（十六進位的 CBOR map）解成值。map 內的鍵順序跟 Lua 的雜湊種子（每個行程隨機）有關，所以比對解開後的值，不比位元組。"""
    return [cbor.loads(bytes.fromhex(l.decode().strip())) for l in out.splitlines()]


NAMES = ("layout_demo", "sleep_virtual", "require_modules")
