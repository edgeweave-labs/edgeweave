"""weave device：節點韌體的建置與真機操作（SPEC-P3）。真機階段也只經過這裡，不直接用 esptool／idf.py flash。

  build <board>     建置韌體（ESP-IDF）。Wi-Fi、Hub 位址、節點名稱與金鑰從 secrets 檔讀（--test-values 用假值）。
  doctor            環境檢查：IDF 版本、工具鏈、序列埠權限、secrets 檔（只看有沒有、欄位齊不齊，不印值）。
  ports             列出看得到的序列埠（只列名稱，不開啟）。
  timeline <節點>   讀 Hub 的 trace 檔，印節點的來去時間線與空窗（cli/timeline.py）。
  health <節點>     這段時間重開機幾次、為什麼、最近一次異常前的 log、已連續開機多久（cli/health.py）。
  reboot <節點>     經 Hub 請裝置重開機（sys.firmware.restart），等它回來並用開機序號／log epoch 證明（cli/reboot.py）。
  ops <節點>        CLI 與工作台對這台裝置做過的操作（Hub 記的 ops.jsonl；cli/ops.py）。
  diagnose <節點>   把上面這些加上裝置 log、畫面、操作紀錄收成一個資料夾，第一行是結論（cli/diagnose.py）；只讀。
  usb <動作>        USB 線上的裝置（要先在裝置上打開除錯模式）：截圖、按鍵、觸控、紀錄、裝 App、設定、重開、睡眠（cli/usbdev.py）。
  backup/flash/restore   真機操作。預設只印「會執行什麼」（計畫），要真的做必須加 --execute；
                    A 段（沒有板子）一律只看計畫。flash 只肯燒「用真的 secrets 建的映像」，而且要有驗證過的備份。

規則（照 DESIGN.md §5.1）：驗收要即時證據（node id＋boot id＋從節點讀回的畫面），「燒成功」不算。
"""
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IDF_VERSION = "v5.5.2"
import plugins  # noqa: E402
from plugins import sources as board_sources  # noqa: E402
from cli import devboards  # noqa: E402
from cli.lang import T  # noqa: E402
from sdk_path import SDK_ROOT  # noqa: E402

SECRETS_DIR = plugins.secrets_dir()                  # edgeweave.toml 的 secrets_dir；預設 ~/.config/edgeweave
SECRETS = SECRETS_DIR / "edgeweave.env"
TEST_ENV = ROOT / "config" / "test-build.env"
REQUIRED_FIELDS = ["EDGEWEAVE_WIFI_SSID", "EDGEWEAVE_WIFI_PASSWORD", "EDGEWEAVE_HUB_HOST", "EDGEWEAVE_HUB_PORT",
                   "EDGEWEAVE_NODE_NAME", "EDGEWEAVE_NODE_KEY"]
BOARDS = devboards.BoardTable()          # 板子的資料（短名、MAC 前綴、secrets 檔、reset 方式…）在各板子包 board.toml 的 [device]；這裡不留表
DEFAULT_RESET_AFTER = "hard_reset"
RESCUE_MAX_BYTES = 0x300000          # factory 分區的大小（firmware/idf/metalio/partitions.csv）：救援映像一定要放得進去
FACTORY_OFFSET = 0x20000             # 同一份分區表：factory 的起點
OTADATA_OFFSET, OTADATA_SIZE = 0x10000, 0x2000
DRILL_VERSION = re.compile(r"drill-[A-Za-z0-9._-]{1,34}")


def reset_after(info):
    """燒完／備份完要回到 app 時，esptool 最後一步用的 --after 值：板子表有 reset_after 就用它，否則 hard_reset。"""
    return info.get("reset_after", DEFAULT_RESET_AFTER)


def reboot_title(info, what):
    """最後一步（重開機）的標題：照實說這塊板子用哪種 reset，不再一律宣稱 hard reset 已驗證。"""
    mode = reset_after(info)
    if mode == DEFAULT_RESET_AFTER:
        return T("cli.device.step.reboot_hard", what=what)
    return T("cli.device.step.reboot_other", what=what, mode=mode)


def same_port(a, b):
    """兩條路徑是不是同一個序列埠：--port 常給 /dev/serial/by-id/... 符號連結，list_ports() 回的是真實路徑，所以比真實路徑。"""
    return os.path.realpath(a) == os.path.realpath(b)


def board_names():
    """板子清單（--help 與錯誤訊息用）：從 BOARDS 產生，加新板子不用改說明文字。"""
    return listed(BOARDS)


def env_help():
    return T("cli.device.h_env", files=listed(T("cli.device.h_env_board", board=k, file=v.get("env", SECRETS.name)) for k, v in BOARDS.items()))


class DeviceError(Exception):
    pass


def listed(items):
    """Several names in one text, with the list separator of the language."""
    return T("cli.list_sep").join(items)


# ---------------------------------------------------------------- 路徑與環境

def board_info(name):
    for k, v in BOARDS.items():
        if name in (k, v["board"]):
            return k, v
    raise DeviceError(T("cli.device.err.board", name=name, boards=board_names()))


def idf_dir():
    """~/Projects/.tools/esp-idf-v5.5.2（和電子紙專案的 scripts/bootstrap-idf.sh 同一個位置與版本）。EDGEWEAVE_IDF_DIR 可覆蓋。"""
    if os.environ.get("EDGEWEAVE_IDF_DIR"):
        return Path(os.environ["EDGEWEAVE_IDF_DIR"])
    try:
        common = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--git-common-dir"], capture_output=True, text=True,
                                timeout=10).stdout.strip()
        main_checkout = (ROOT / common).resolve().parent if common else ROOT
    except (OSError, subprocess.SubprocessError):
        main_checkout = ROOT
    return main_checkout.parent / ".tools" / ("esp-idf-" + IDF_VERSION)


def project_dir(key):
    """The ESP-IDF project of a board: `idf/` of the board pack (or device product) whose board.toml is this board.
    Packs are found through the `boards` setting (plugins/sources.py); the platform has no firmware of its own."""
    want = BOARDS[key]["board"]
    for pack in board_sources.board_packs():
        if board_sources.pack_board_id(pack) == want and (pack / "idf" / "CMakeLists.txt").is_file():
            return pack / "idf"
    raise DeviceError(T("cli.device.err.no_pack", key=key, id=want))


def build_root(key):
    """這塊板子的建置放哪：板子包自己的 build/（EDGEWEAVE_DEVICE_BUILD 設了就是 <那個資料夾>/<板子>）。平台自己的 build/ 不放韌體。"""
    return devboards.build_root(key, project_dir(key).parent)


def build_dir(key, rescue=False):
    """建置目錄。救援映像自己一個目錄（idf-<板子>-rescue）：公告與一般燒錄預設都看一般那個，不會誤拿救援映像。"""
    return build_root(key) / "fw" / ("idf-" + key + ("-rescue" if rescue else ""))


def sdk_of(pack):
    """板子包釘住的 SDK（deps/edgeweave-sdk）：韌體用它建，不用平台的。"""
    sdk = devboards.pack_sdk(pack)
    if sdk is None:
        raise DeviceError(T("cli.device.err.no_sdk", pack=pack))
    return sdk


def check_rescue_size(app_bytes):
    """救援映像要放得進 factory（RESCUE_MAX_BYTES）；超過就是建置有問題（不該把系統層或字型帶進來）。"""
    if app_bytes > RESCUE_MAX_BYTES:
        raise DeviceError(T("cli.device.err.rescue_size", size=app_bytes, max=RESCUE_MAX_BYTES))


def idf_run(args, cwd, log, timeout=1800, env_extra=None):
    """在 ESP-IDF 環境裡跑指令（子行程；不改呼叫者的環境）。輸出全部寫進 log 檔，回傳結束碼。"""
    script = 'export IDF_TARGET=${IDF_TARGET:-esp32s3}; source "$1/export.sh" >/dev/null 2>&1 || exit 97; shift; exec "$@"'
    env = dict(os.environ, TMPDIR="/var/tmp", **(env_extra or {}))
    env.pop("IDF_PATH", None)
    with open(log, "ab") as f:
        f.write(("\n$ %s\n" % " ".join(shlex.quote(str(a)) for a in args)).encode())
        f.flush()
        try:
            r = subprocess.run(["bash", "-c", script, "idf", str(idf_dir())] + [str(a) for a in args], cwd=cwd, env=env,
                               stdout=f, stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            f.write(b"\n[timeout]\n")
            return 124
    return r.returncode


# ---------------------------------------------------------------- 設定檔 → C 標頭

def c_string(s):
    out = []
    for b in s.encode("utf-8"):
        out.append(chr(b) if 0x20 <= b < 0x7f and chr(b) not in '"\\?' else "\\%03o" % b)
    return '"' + "".join(out) + '"'


def load_values(test_values, env_path=None):
    """讀建置要用的值（不印、不寫 log）。回傳 (dict, 來源說明)。欄位缺或不合就丟 DeviceError，說明要放什麼。"""
    from hub import auth
    path = Path(env_path) if env_path else (TEST_ENV if test_values else SECRETS)
    try:
        env = auth.load_env(path, require_private=not test_values)
    except auth.AuthError as e:
        raise DeviceError(str(e)) from None
    missing = [k for k in REQUIRED_FIELDS if not env.get(k)]
    if missing:
        raise DeviceError(T("cli.device.err.env_missing", path=path, fields=listed(missing)))
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", env["EDGEWEAVE_NODE_NAME"]):
        raise DeviceError(T("cli.device.err.node_name"))
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", env["EDGEWEAVE_HUB_HOST"]):
        raise DeviceError(T("cli.device.err.hub_host"))
    if not env["EDGEWEAVE_HUB_PORT"].isdigit() or not 0 < int(env["EDGEWEAVE_HUB_PORT"]) < 65536:
        raise DeviceError(T("cli.device.err.hub_port"))
    if not 1 <= len(env["EDGEWEAVE_WIFI_SSID"].encode()) <= 32 or not 8 <= len(env["EDGEWEAVE_WIFI_PASSWORD"].encode()) <= 63:
        if not test_values or len(env["EDGEWEAVE_WIFI_SSID"]) == 0:
            raise DeviceError(T("cli.device.err.wifi"))
    try:
        key = auth.parse_key(env["EDGEWEAVE_NODE_KEY"], "EDGEWEAVE_NODE_KEY")
    except auth.AuthError as e:
        raise DeviceError(str(e)) from None
    if not test_values and key == bytes(len(key)):
        raise DeviceError(T("cli.device.err.zero_key"))
    return {"env": env, "key": key, "path": str(path)}


def config_header(v, fw_version="unknown"):
    e = v["env"]
    key = ",".join("0x%02x" % b for b in v["key"])
    return ("/* 由 bin/weave device build 產生；內含 Wi-Fi 與節點金鑰，不進 repo、不進 log。 */\n"
            "#define EW_WIFI_SSID %s\n#define EW_WIFI_PASSWORD %s\n#define EW_HUB_HOST %s\n#define EW_HUB_PORT %d\n"
            "#define EW_NODE_NAME %s\n#define EW_NODE_KEY_BYTES {%s}\n#define EW_FW_VERSION %s\n") % (
        c_string(e["EDGEWEAVE_WIFI_SSID"]), c_string(e["EDGEWEAVE_WIFI_PASSWORD"]), c_string(e["EDGEWEAVE_HUB_HOST"]),
        int(e["EDGEWEAVE_HUB_PORT"]), c_string(e["EDGEWEAVE_NODE_NAME"]), key, c_string(fw_version))


# ---------------------------------------------------------------- build

def default_fw_version(pack=None):
    """預設版號 git-<短版號>：韌體是從板子包建的，所以用板子包的 commit（沒給板子包才用平台的）。"""
    g = devboards.git_head(pack or ROOT, short=True)
    return ("git-" + g) if g else "unknown"


def default_env(board_key):
    """這塊板子預設的 secrets 檔（--env 沒給時用；不用全板共用一份，免得燒錯身分）。"""
    return SECRETS_DIR / board_info(board_key)[1].get("env", SECRETS.name)


KEEP_ON_MOVE = ("config", "sdkconfig.overlay")      # what `build()` wrote into the build folder itself before it asked for the refresh


def refresh_sdkconfig(project, out, extra=b""):
    """sdkconfig.defaults 變了就丟掉 build 目錄裡舊的 sdkconfig，讓 idf.py 照新的 defaults 重產。
    舊的 sdkconfig 裡「# X is not set」也算有值，defaults 新加的選項永遠不會生效
    （2026-11-19：NVS_PERSIST 加進 defaults 卻沒進韌體，bond 每次醒來都掉）。回傳有沒有重產。
    專案搬家（韌體專案現在在板子包／裝置產品的 repo，不在平台裡）也算變了：戳記第二行記專案的路徑，路徑不同（或 CMake 快取記的來源目錄不是這個專案）
    就把建置目錄清到只剩 config／sdkconfig.overlay：CMakeCache 與 bootloader 等子建置都記著舊的來源目錄，留著 cmake 會拒絕配置。"""
    defaults = Path(project) / "sdkconfig.defaults"
    if not defaults.exists():
        return False
    want = hashlib.sha256(defaults.read_bytes() + extra).hexdigest()   # extra＝--sdk-opt 的覆蓋內容：開關一個選項也要重產 sdkconfig
    where = str(Path(project).resolve())
    stamp = Path(out) / "sdkconfig.defaults.sha256"
    cfg = Path(out) / "sdkconfig"
    lines = stamp.read_text().split("\n") if stamp.exists() else []
    have = lines[0].strip() if lines and lines[0].strip() else None
    have_where = lines[1].strip() if len(lines) > 1 and lines[1].strip() else None
    cache_src = None
    if (Path(out) / "CMakeCache.txt").exists():
        m = re.search(r"(?m)^CMAKE_HOME_DIRECTORY:[A-Z]+=(.*)$", (Path(out) / "CMakeCache.txt").read_text(errors="replace"))
        cache_src = m.group(1).strip() if m else None
    moved = (have_where is not None and have_where != where) or (cache_src is not None and Path(cache_src).resolve() != Path(where))
    if have == want and cfg.exists() and not moved:
        return False
    redone = cfg.exists()
    if redone:
        cfg.unlink()
    if moved:
        for p in Path(out).iterdir():
            if p.name in KEEP_ON_MOVE:
                continue
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink()
    Path(out).mkdir(parents=True, exist_ok=True)
    stamp.write_text(want + "\n" + where + "\n")
    return redone


SDK_OPT = re.compile(r'CONFIG_[A-Z0-9_]+=(?:y|n|-?\d+|0x[0-9a-fA-F]+|"[^"\\\n]*")')


def check_sdk_opts(opts):
    """--sdk-opt 的格式（CONFIG_名字=y／n／數字／"字串"）；其他一律拒絕，不讓任意文字進 sdkconfig。"""
    for o in opts:
        if not SDK_OPT.fullmatch(o):
            raise DeviceError(T("cli.device.err.sdk_opt", got=repr(o)))
    return list(opts)


def build(board, test_values, env_path=None, log_dir=None, fw_version=None, sdk_opts=(), rescue=False):
    """回傳 dict（ok、size、free…）。完整輸出在 log 檔。sdk_opts：額外的 sdkconfig 選項（例如 CONFIG_EW_EPD_BENCH=y，試驗用的程式），
    寫進建置目錄的 sdkconfig.overlay 疊在專案的 sdkconfig.defaults 之後；用了它的映像在 build-info.json 標出 sdk_opts。
    rescue：建 factory 救援映像（CONFIG_EW_RESCUE_IMAGE=y，建置目錄另一個，build-info.json 標 role: rescue，大小要放得進 factory；
    預設版號 v0.0.0-rescue：比任何正式版都舊，Hub 才會把公告的版本推給它）。"""
    key, info = board_info(board)
    if rescue:
        if not info.get("rescue"):
            raise DeviceError(T("cli.device.err.no_rescue_build", key=key))
        sdk_opts = list(sdk_opts) + ["CONFIG_EW_RESCUE_IMAGE=y"]
        fw_version = fw_version or "v0.0.0-rescue"
    sdk_opts = check_sdk_opts(sdk_opts)
    v = load_values(test_values, env_path or (None if test_values else default_env(key)))   # --test-values 不需要 secrets 檔（這塊板子還沒有自己的 secrets 檔）
    project = project_dir(key)
    pack = project.parent
    sdk = sdk_of(pack)                                   # 板子包釘住的 SDK：契約標頭、板子標頭、內嵌 runtime、CMake 的來源全部用它，不用平台的
    fw_version = fw_version or os.environ.get("EDGEWEAVE_FW_VERSION") or default_fw_version(pack)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", fw_version):
        raise DeviceError(T("cli.device.err.fw_version"))
    if not idf_dir().joinpath("export.sh").exists():
        raise DeviceError(T("cli.device.err.no_idf", version=IDF_VERSION, path=idf_dir()))
    root = devboards.build_root(key, pack)
    out = build_dir(key, rescue)
    differs = bool(devboards.git_head(sdk) and devboards.git_head(SDK_ROOT) and devboards.git_head(sdk) != devboards.git_head(SDK_ROOT))
    if differs:                                          # 不擋：板子包釘的版本就是它要的版本
        print(T("cli.device.sdk_differs", board=key, pack_sdk=devboards.git_head(sdk, short=True), platform_sdk=devboards.git_head(SDK_ROOT, short=True)), file=sys.stderr, flush=True)
    (out / "config").mkdir(parents=True, exist_ok=True)
    cfg = out / "config" / "edgeweave_config.h"
    fd = os.open(cfg, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(config_header(v, fw_version))
    log = Path(log_dir or root / "logs") / ("device-build-%s%s-%s.log" % (key, "-rescue" if rescue else "", time.strftime("%Y%m%d-%H%M%S")))
    log.parent.mkdir(parents=True, exist_ok=True)
    gen = root / "gen"
    rt_embed = root / "rt_embed.c"                  # 內建 Lua 檔的位元碼（SDK 的 Makefile 是唯一的產生規則，Hub 上的 weave-rt 用同一個）
    # 這個板子包的 SDK 自己的規則，輸出進板子包的 build/；子行程的環境不帶平台的 EDGEWEAVE_BUILD／EDGEWEAVE_SDK
    sdk_env = dict(os.environ, EDGEWEAVE_BUILD=str(root), EDGEWEAVE_SDK=str(sdk), PYTHONDONTWRITEBYTECODE="1")
    root.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["make", "-s", "-C", str(sdk), "BUILD=%s" % root, "gen", str(rt_embed)], capture_output=True, text=True, env=sdk_env)
    if r.returncode != 0:
        raise DeviceError(T("cli.device.err.sdk_make", sdk=sdk, output=r.stdout[-300:] + r.stderr[-300:]))
    # 節點韌體的 profile：有 node.toml 的板子包用它產生韌體板子標頭（board.toml 含韌體做不到的種類，
    # 例如啟動器板的 sys.launcher，gen_board.py 會拒絕）。verdict 閘門照舊看 board.toml。
    profile = pack / "node.toml" if (pack / "node.toml").is_file() else pack / "board.toml"
    r = subprocess.run([sys.executable, str(sdk / "firmware" / "tools" / "gen_board.py"), str(profile), str(gen / ("board_%s.h" % key))],
                       cwd=pack, capture_output=True, text=True, env=sdk_env)
    if r.returncode != 0:
        raise DeviceError(T("cli.device.err.board_header", output=(r.stderr or r.stdout)[-300:]))
    overlay = out / "sdkconfig.overlay"
    overlay_text = "".join(o + "\n" for o in sdk_opts)
    if sdk_opts:
        overlay.write_text(overlay_text)
    elif overlay.exists():
        overlay.unlink()                         # 上一次用過 --sdk-opt，這一次沒有：不要殘留
    refresh_sdkconfig(project, out, overlay_text.encode())
    args = ["idf.py", "-B", str(out), "-DSDKCONFIG=%s" % (out / "sdkconfig"), "-DEW_GEN_DIR=%s" % gen,
            "-DEW_CONFIG_DIR=%s" % (out / "config"),
            "-DEW_RT_EMBED_C=%s" % rt_embed, "-DEW_PLATFORM=%s" % ROOT]       # EW_PLATFORM: build-time tools of the platform (system apps table, fonts); they run on the pack's SDK (EDGEWEAVE_SDK)
    # 一律明寫 SDKCONFIG_DEFAULTS（CMake 快取會記住上一次的值：上一次帶了覆蓋檔、這一次沒有時，不明寫會指向已經刪掉的檔案而配置失敗）
    args.append("-DSDKCONFIG_DEFAULTS=%s" % (project / "sdkconfig.defaults") + (";%s" % overlay if sdk_opts else ""))
    args.append("build")
    rc = idf_run(args, project, log, env_extra={"EDGEWEAVE_BUILD": str(root), "EDGEWEAVE_SDK": str(sdk),
                                              "IDF_TARGET": info["chip"] or "esp32s3"})
    text = log.read_text(errors="replace")
    res = {"ok": rc == 0, "board": info["board"], "build_dir": str(out), "log": str(log), "values": "test" if test_values else "real",
           "idf": IDF_VERSION, "fw_version": fw_version, "sdk_opts": sdk_opts, "role": "rescue" if rescue else "main",
           "pack": str(pack), "sdk": str(sdk), "sdk_git": devboards.git_head(sdk), "platform_sdk_git": devboards.git_head(SDK_ROOT), "sdk_differs": differs}
    m = re.search(r"binary size (0x[0-9a-f]+) bytes\. Smallest app partition is (0x[0-9a-f]+) bytes\. (0x[0-9a-f]+) bytes \((\d+)%\) free", text)
    if rc == 0 and m:
        res.update(app_bytes=int(m.group(1), 16), slot_bytes=int(m.group(2), 16), free_bytes=int(m.group(3), 16), free_percent=int(m.group(4)))
    if rc != 0:
        res["errors"] = [l[:200] for l in text.splitlines() if "error:" in l or "FAILED:" in l or "CMake Error" in l][:8]
    if rc == 0:
        app = next(iter(sorted(out.glob("edgeweave_*.bin"))), None)
        res["app_image"] = str(app) if app else None
        if rescue and app is not None:
            try:
                check_rescue_size(app.stat().st_size)
            except DeviceError as e:
                res["ok"], res["errors"] = False, [str(e)]
        meta = {"board": info["board"], "values": res["values"], "fw_version": fw_version, "node_name": v["env"]["EDGEWEAVE_NODE_NAME"],
                "role": res["role"],
                "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "idf": IDF_VERSION, "sdk_opts": sdk_opts,
                "app_sha256": hashlib.sha256(app.read_bytes()).hexdigest() if app else None,
                "git": subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(),
                "project_git": subprocess.run(["git", "-C", str(project), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(),
                "sdk_git": res["sdk_git"], "platform_sdk_git": res["platform_sdk_git"]}
        (out / "build-info.json").write_text(json.dumps(meta, indent=1))
    return res


# ---------------------------------------------------------------- doctor

def doctor_checks():
    """[(名稱, 'ok'|'warn'|'missing', 說明, 怎麼修)]。不開序列埠、不印任何機密的值。"""
    out = []
    d = idf_dir()
    if (d / "export.sh").exists():
        tag = subprocess.run(["git", "-C", str(d), "describe", "--tags", "--exact-match"], capture_output=True, text=True).stdout.strip()
        out.append(("ESP-IDF", "ok" if tag == IDF_VERSION else "missing", T("cli.device.doc.idf", path=d, tag=tag or T("cli.device.doc.no_tag")),
                    T("cli.device.doc.idf_fix")))
    else:
        out.append(("ESP-IDF", "missing", T("cli.device.doc.absent", path=d), T("cli.device.doc.idf_fix")))
    tools = Path.home() / ".espressif" / "tools"
    for name, exe in ((T("cli.device.doc.toolchain"), "xtensa-esp-elf"), ("cmake", "cmake"), ("ninja", "ninja")):
        base = tools / exe
        found = None
        if base.is_dir():
            for p in base.rglob("*"):
                if p.is_file() and p.name in ("xtensa-esp32s3-elf-gcc", "cmake", "ninja") and os.access(p, os.X_OK):
                    found = p
                    break
        out.append((name, "ok" if found else "missing", str(found) if found else T("cli.device.doc.no_tool", tool=exe),
                    T("cli.device.doc.tool_fix", idf=d, tool=exe)))
    esptool = Path.home() / ".espressif" / "python_env"
    out.append((T("cli.device.doc.idf_python"), "ok" if esptool.is_dir() and any(esptool.iterdir()) else "missing", str(esptool),
                "%s/install.sh esp32s3" % d))
    ports = list_ports()
    if ports:
        bad = [p for p in ports if not os.access(p["path"], os.R_OK | os.W_OK)]
        out.append((T("cli.device.doc.ports"), "warn" if bad else "ok", T("cli.device.doc.ports_found", n=len(ports), ports=listed(p["path"] + (T("cli.device.doc.no_access") if p in bad else "") for p in ports)),
                    T("cli.device.doc.ports_fix")))
    else:
        out.append((T("cli.device.doc.ports"), "warn", T("cli.device.doc.no_ports"), T("cli.device.doc.no_ports_fix")))
    for bkey, binfo in BOARDS.items():
        sec = SECRETS_DIR / binfo.get("env", SECRETS.name)
        if not sec.exists():
            out.append((T("cli.device.doc.secrets", board=bkey), "warn", T("cli.device.doc.secrets_absent", path=sec),
                        T("cli.device.doc.secrets_absent_fix")))
            continue
        mode = sec.stat().st_mode & 0o777
        try:
            from hub import auth
            env = auth.load_env(sec, require_private=False)
            missing = [k for k in REQUIRED_FIELDS if not env.get(k)]
        except Exception as e:  # noqa: BLE001
            env, missing = {}, [T("cli.device.doc.unreadable", error=e)]
        if mode & 0o077:
            out.append((T("cli.device.doc.secrets", board=bkey), "missing", T("cli.device.doc.secrets_mode", path=sec, mode="%o" % mode), "chmod 600 %s" % sec))
        elif missing:
            out.append((T("cli.device.doc.secrets", board=bkey), "missing", T("cli.device.doc.secrets_missing", path=sec, fields=listed(missing)), T("cli.device.doc.secrets_missing_fix")))
        else:
            out.append((T("cli.device.doc.secrets", board=bkey), "ok", T("cli.device.doc.secrets_ok", path=sec, mode="%o" % mode), ""))
    out.append((T("cli.device.doc.test_env"), "ok" if TEST_ENV.exists() else "missing", str(TEST_ENV), "git checkout config/test-build.env"))
    bi = None
    for k in BOARDS:                                  # 最近一次建置：各板子包自己的 build/ 裡最新的 build-info.json
        try:
            cand = build_dir(k) / "build-info.json"
        except DeviceError:                           # 這塊板子沒有板子包（只有型號）
            continue
        if cand.exists() and (bi is None or cand.stat().st_mtime > bi.stat().st_mtime):
            bi = cand
    if bi is not None:
        m = json.loads(bi.read_text())
        out.append((T("cli.device.doc.last_build"), "ok", T("cli.device.doc.build", board=m["board"], values=m["values"], at=m["built_at"]),
                    ""))
    else:
        out.append((T("cli.device.doc.last_build"), "warn", T("cli.device.doc.no_build"), T("cli.device.doc.no_build_fix")))
    return out


def list_ports():
    """看得到的序列埠（只列出、不開啟）。"""
    found = []
    for pat in ("/dev/ttyACM*", "/dev/ttyUSB*"):
        for p in sorted(Path("/").glob(pat[1:])):
            found.append({"path": str(p)})
    by_id = Path("/dev/serial/by-id")
    if by_id.is_dir():
        for p in sorted(by_id.iterdir()):
            real = str(p.resolve())
            for f in found:
                if f["path"] == real:
                    f["by_id"] = p.name        # 名稱裡帶 USB 序號（ESP32-S3 的序號就是 MAC）
    return found


# ---------------------------------------------------------------- 免按鍵接線：等醒來＋自動進下載模式
#
# 實測（2026-11-16，真機）：這塊板子平常在深睡USB 不會出現；醒來約 15–30 分鐘一次、
# USB 出現約半分鐘。esptool 的標準 RTS/DTR 自動 reset 在它身上有效：醒著時連上
# 就直接進 ROM 下載模式不用按 BOOT／RESET。所以以後燒錄／備份一律走這條路，
# BOOT＋RESET 只留給變磚救援。燒完用 --after 重開機（預設 hard_reset，不斷電已驗證；metalio 用 watchdog_reset，見 BOARDS reset_after）。

def pick_port(ports, mac_prefix, by_id_hint=None):
    """從 list_ports() 的結果挑板子：by_id 含 MAC 前綴的優先（ESP32-S3 原生 USB 的序號就是 MAC）；
    橋接晶片的板子（CH340 這類，by_id 沒有 MAC）用 by_id_hint（by_id 名稱開頭）認，認到之後身分仍由 chip_id 的 MAC 前綴確認；
    完全沒有序號資訊且只有一個埠時用那個。回傳路徑；一個都沒有回傳 None；多個對不上就丟 DeviceError（要 --port 指明）。"""
    norm = mac_prefix.lower().replace(":", "")
    matched = [p["path"] for p in ports
               if norm in (p.get("by_id") or "").lower().replace(":", "")]
    if not matched and by_id_hint:
        matched = [p["path"] for p in ports if (p.get("by_id") or "").lower().startswith(by_id_hint.lower())]
    if len(matched) == 1:
        return matched[0]
    if matched:
        raise DeviceError(T("cli.device.err.ports_many", ports=listed(matched)))
    with_id = [p["path"] for p in ports if p.get("by_id")]
    if len(ports) == 1 and not with_id:
        return ports[0]["path"]                    # 沒有任何序號資訊：只有一個埠就用它（身分後面 chip_id 會再驗）
    if with_id:
        raise DeviceError(T("cli.device.err.ports_other", mac=mac_prefix, ports=listed(with_id)))
    return None


def read_mac_via_esptool(info, port, log_path):
    """chip_id 讀一次：成功回傳 MAC（順便證明已在下載模式）；連不上回傳 None。唯讀不寫 flash。"""
    r = idf_run(esptool(info, port, "chip_id"), Path.cwd(), log_path, timeout=120)
    if r != 0:
        return None
    ms = re.findall(r"MAC: ([0-9a-fA-F:]{17})", Path(log_path).read_text(errors="replace"))
    return ms[-1].lower() if ms else None


def wait_and_enter_download(info, want, mac_prefix, timeout_s, log_path, say, poll_s=2.0):
    """等到板子出現（深睡時 USB 不在；醒來約 15–30 分鐘一次）並自動進下載模式，全程不用按鍵。
    want 是 --port 指定的路徑（可省略自動找）；回傳可用的序列埠。等不到就丟 DeviceError。"""
    deadline = time.monotonic() + max(0, timeout_s)
    tried, last_say = set(), 0.0
    while True:
        ports = list_ports()
        present = {p["path"] for p in ports}
        tried.intersection_update(present)        # 消失過的埠（睡著了）下次出現再試
        cand = real = None
        if want:
            real = os.path.realpath(want)          # --port 可能是 by-id 符號連結：用真實路徑比對，交給 esptool 的仍是使用者給的路徑
            if real in present:
                cand = want
        else:
            cand = real = pick_port(ports, mac_prefix, info.get("usb_by_id"))
        if cand is not None and real not in tried:
            say(T("cli.device.dl.try", port=cand))
            mac = read_mac_via_esptool(info, cand, log_path)
            if mac is not None and mac.startswith(mac_prefix.lower()):
                say(T("cli.device.dl.in", mac=mac))
                return cand
            if mac is not None:
                raise DeviceError(T("cli.device.err.other_board", mac=mac, prefix=mac_prefix))
            tried.add(real)                       # 沒連上（可能剛好睡著）：繼續等下一次醒來
        now = time.monotonic()
        if now >= deadline:
            raise DeviceError(T("cli.device.err.no_board", s="%.0f" % timeout_s))
        if now - last_say >= 120:
            say(T("cli.device.dl.wait"))
            last_say = now
        time.sleep(min(poll_s, max(0, deadline - now)) or 0.1)


# ---------------------------------------------------------------- 真機操作的計畫

def esptool(info, port, *rest, after="no_reset"):
    """esptool 4.13（ESP-IDF 5.5 內附）的寫法：底線。--after 預設 no_reset（中間步驟不斷電）；
    最後一步用 hard_reset 重開機進新韌體（2026-11-16 真機驗證過：不斷電、自己開機連回 Hub）。"""
    return ["python", "-m", "esptool", "--chip", info["chip"], "--port", port, "--before", "default_reset", "--after", after] + list(rest)


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def private_file(path):
    """先建好只有自己能讀寫（0600）的空檔，之後不論誰往裡面寫（esptool、這支程式）權限都不變：整顆 flash 含 Wi-Fi 密碼與裝置金鑰。"""
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
    os.chmod(path, 0o600)


def backup_plan(key, port, out_dir):
    """備份整顆 flash：先確認身分（chip_id），讀一次存檔，再請裝置自己把整顆 flash 算一次 MD5 和檔案比對（verify_flash），一樣才算備份驗證過。
    裝置算 MD5 時重新讀了一遍 flash，所以讀錯、傳錯、存檔壞掉都抓得到，不必把整顆再傳一次（16MB 經原生 USB 傳一次約 25 分鐘）。
    flash 的三個參數明寫 keep：否則 esptool 會先改映像檔頭再比，比的就不是備份檔。回傳 (步驟清單, 備份檔路徑)。"""
    info = BOARDS[key]
    out_dir = Path(out_dir)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = out_dir / ("%s-%s.bin" % (key, stamp))
    n = "0x%x" % info["flash_bytes"]
    size = "0x%x" % info["flash_bytes"]
    steps = [
        (T("cli.device.step.identity", mac=info["mac_prefix"]), esptool(info, port, "chip_id")),
        (T("cli.device.step.flash_size", hex=size, n=info["flash_bytes"]),
         esptool(info, port, "flash_id")),
        (T("cli.device.step.read_all", file=path), esptool(info, port, "read_flash", "0x0", n, str(path))),
        (T("cli.device.step.verify_backup"),
         esptool(info, port, "verify_flash", "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep", "0x0", str(path))),
        (T("cli.device.step.check_backup", n=info["flash_bytes"]), None),
        (reboot_title(info, T("cli.device.step.to_app")),
         esptool(info, port, "chip_id", after=reset_after(info))),
    ]
    return steps, path


def verify_backup_manifest(path):
    """備份檔旁邊的 .json 必須存在、verified 為真、sha256 與大小對得上，回傳 manifest。"""
    p = Path(path)
    m = p.with_suffix(".json")
    if not p.exists() or not m.exists():
        raise DeviceError(T("cli.device.err.no_backup", path=p, json=m.name))
    meta = json.loads(m.read_text())
    if not meta.get("verified") or meta.get("sha256") != sha256_file(p) or meta.get("size") != p.stat().st_size:
        raise DeviceError(T("cli.device.err.bad_backup", path=p))
    return meta


def flash_plan(key, port, backup, rescue=False):
    """回傳 (步驟, 附帶資訊, 現在不能執行的原因清單)。原因清單不空時 --execute 會拒絕；只看計畫的人仍看得到會執行什麼。
    rescue：把救援映像（build --rescue）寫進 factory、清 otadata（讓 bootloader 開 factory，證明救援映像開得起來；
    Hub 再把公告的版本推進 OTA 槽）。這是 factory 唯一一次不經 OTA 的寫入：不碰 bootloader、分區表、nvs、OTA 槽的內容。"""
    info = BOARDS[key]
    if rescue:
        return rescue_flash_plan(key, port, backup)
    problems, extra = [], {}
    try:
        bd = build_dir(key)
    except DeviceError as e:                 # 沒有這塊板子的板子包：還是印得出計畫，只是不能執行
        bd = None
        problems.append(str(e))
    bi = bd / "build-info.json" if bd else None
    if bi is None:
        pass
    elif not bi.exists():
        problems.append(T("cli.device.err.not_built", key=key))
    else:
        meta = json.loads(bi.read_text())
        extra.update(image_values=meta["values"], app_sha256=meta["app_sha256"])
        if meta["values"] != "real":
            problems.append(T("cli.device.err.fake_build", key=key))
    try:
        extra["backup_sha256"] = verify_backup_manifest(backup)["sha256"]
    except DeviceError as e:
        problems.append(str(e))
    verify = ["@flash_args"]
    fa = bd / "flash_args" if bd else None
    if fa and fa.exists():        # verify_flash 不收 --flash_mode 這類選項，所以只取「位址 檔案」的行
        verify = [t for line in fa.read_text().splitlines() if not line.startswith("--") for t in line.split()]
    size = "0x%x" % info["flash_bytes"]
    steps = [
        (T("cli.device.step.identity", mac=info["mac_prefix"]), esptool(info, port, "chip_id")),
        (T("cli.device.step.flash_size", hex=size, n=info["flash_bytes"]),
         esptool(info, port, "flash_id")),
        (T("cli.device.step.write"),
         esptool(info, port, "write_flash", "@flash_args")),
        (T("cli.device.step.verify"), esptool(info, port, "verify_flash", *verify)),
        (reboot_title(info, T("cli.device.step.to_new")),
         esptool(info, port, "chip_id", after=reset_after(info))),
    ]
    return steps, extra, problems


def rescue_flash_plan(key, port, backup):
    """flash_plan(rescue=True)：factory ← 救援映像、清 otadata、驗證、重開機（最後一步 reset_after）。"""
    info = BOARDS[key]
    if not info.get("rescue"):
        raise DeviceError(T("cli.device.err.no_rescue", key=key))
    problems, extra = [], {}
    try:
        bd = build_dir(key, rescue=True)
    except DeviceError as e:
        problems.append(str(e))
        bd = Path("/nonexistent")
    bi = bd / "build-info.json"
    app = next(iter(sorted(bd.glob("edgeweave_*.bin"))), None)
    if not bi.exists() or app is None:
        problems.append(T("cli.device.err.rescue_not_built", key=key))
    else:
        meta = json.loads(bi.read_text())
        extra.update(image_values=meta["values"], app_sha256=meta["app_sha256"], image_role=meta.get("role"))
        if meta.get("role") != "rescue":
            problems.append(T("cli.device.err.not_rescue", path=bd))
        if meta["values"] != "real":
            problems.append(T("cli.device.err.rescue_fake", key=key))
        if meta.get("app_sha256") != sha256_file(app):
            problems.append(T("cli.device.err.rescue_sha"))
        if app.stat().st_size > RESCUE_MAX_BYTES:
            problems.append(T("cli.device.err.rescue_fit", size=app.stat().st_size, max=RESCUE_MAX_BYTES))
    try:
        extra["backup_sha256"] = verify_backup_manifest(backup)["sha256"]
    except DeviceError as e:
        problems.append(str(e))
    img = str(app) if app else T("cli.device.step.rescue_file")
    size = "0x%x" % info["flash_bytes"]
    factory, otadata = "0x%x" % FACTORY_OFFSET, ("0x%x" % OTADATA_OFFSET, "0x%x" % OTADATA_SIZE)
    steps = [
        (T("cli.device.step.identity", mac=info["mac_prefix"]), esptool(info, port, "chip_id")),
        (T("cli.device.step.flash_size", hex=size, n=info["flash_bytes"]),
         esptool(info, port, "flash_id")),
        (T("cli.device.step.write_rescue", at=factory),
         esptool(info, port, "write_flash", "--flash_mode", "keep", "--flash_size", "keep", factory, img)),
        (T("cli.device.step.erase_otadata", at=otadata[0], n=otadata[1]),
         esptool(info, port, "erase_region", *otadata)),
        (T("cli.device.step.verify_rescue"), esptool(info, port, "verify_flash", factory, img)),
        (reboot_title(info, T("cli.device.step.to_rescue")),
         esptool(info, port, "chip_id", after=reset_after(info))),
    ]
    return steps, extra, problems


def restore_plan(key, port, backup):
    info = BOARDS[key]
    problems, extra = [], {}
    try:
        extra["backup_sha256"] = verify_backup_manifest(backup)["sha256"]
    except DeviceError as e:
        problems.append(str(e))
    size = "0x%x" % info["flash_bytes"]
    steps = [
        (T("cli.device.step.identity", mac=info["mac_prefix"]), esptool(info, port, "chip_id")),
        (T("cli.device.step.flash_size", hex=size, n=info["flash_bytes"]),
         esptool(info, port, "flash_id")),
        (T("cli.device.step.restore"),
         esptool(info, port, "write_flash", "--flash_mode", "keep", "--flash_size", "keep", "0x0", str(backup))),
        (T("cli.device.step.verify_restore"), esptool(info, port, "verify_flash", "0x0", str(backup))),
        (reboot_title(info, T("cli.device.step.reboot")),
         esptool(info, port, "chip_id", after=reset_after(info))),
    ]
    return steps, extra, problems


def mac_ok(log, prefix):
    """chip_id 步驟的輸出裡的 MAC 要符合這塊板子的前綴（身分檢查：不要寫到別的板子）。"""
    m = re.findall(r"MAC: ([0-9a-fA-F:]{17})", Path(log).read_text(errors="replace"))
    return bool(m) and m[-1].lower().startswith(prefix.lower())


def flash_ok(log, flash_bytes):
    """flash_id 步驟的輸出裡的「Detected flash size」要是這塊板的容量（第二道防線：同晶片不同 flash 的板子也分得開）。"""
    m = re.findall(r"Detected flash size: (\d+(?:\.\d+)?)\s*([KM]B)", Path(log).read_text(errors="replace"))
    if not m:
        return False
    size = float(m[-1][0]) * (1024 * 1024 if m[-1][1] == "MB" else 1024)
    return int(size) == flash_bytes


def run_steps(steps, cwd, log, mac_prefix=None, flash_bytes=None):
    """真的去執行（只有 --execute 才會走到）。身分步驟（chip_id 的 MAC、flash_id 的容量）對不上就停。"""
    results = []
    for title, cmd in steps:
        if cmd is None:
            results.append((title, "manual"))
            continue
        # 讀寫整顆 flash（16MB 經原生 USB 約 25 分鐘）：timeout 跟著放大，其他步驟維持 20 分鐘
        timeout = 3600 if any(k in cmd for k in ("read_flash", "verify_flash")) else 1200
        rc = idf_run(cmd, cwd, log, timeout=timeout)
        if rc == 0 and "chip_id" in cmd and mac_prefix and not mac_ok(log, mac_prefix):
            rc = 98          # 身分不符：這不是我們要寫的那塊板子
        if rc == 0 and "flash_id" in cmd and flash_bytes and not flash_ok(log, flash_bytes):
            rc = 97          # flash 大小不符：板子拿錯了
        results.append((title, rc))
        if rc != 0:
            break
    return results


def finish_backup(path, flash_bytes):
    """檢查備份檔的大小與分區表、寫 manifest。只在 backup_plan 的每一步都成功之後呼叫（裝置的 MD5 已經和檔案對上）。回傳 manifest；不合就丟 DeviceError。"""
    path = Path(path)
    if path.stat().st_size != flash_bytes:
        raise DeviceError(T("cli.device.err.backup_size", n=flash_bytes))
    if path.read_bytes()[0x8000:0x8002] != b"\xaa\x50":
        raise DeviceError(T("cli.device.err.backup_magic"))
    meta = {"verified": True, "sha256": sha256_file(path), "size": flash_bytes, "taken_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "device_md5_matched": True}
    private_file(path.with_suffix(".json"))
    path.with_suffix(".json").write_text(json.dumps(meta, indent=1))
    return meta


# ---------------------------------------------------------------- 有線喚醒（A）與 OTA 公告（B）

WAKE_MAGIC = b"edgeweave-wake\n"


def send_wake(port):
    """對序列埠送喚醒魔術字。板子在有線待命時讀到就會醒來跑一輪；不在待命就只是被序列緩衝收下。"""
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        for _ in range(3):
            os.write(fd, WAKE_MAGIC)
            time.sleep(0.3)
    finally:
        os.close(fd)


def hub_file_for(explicit=None):
    from cli import hubfile
    cands = [explicit, str(Path.home() / ".local" / "state" / "edgeweave" / "hub.json"), str(hubfile.DEFAULT)]
    for c in cands:
        if c and Path(c).exists():
            return Path(c)
    raise DeviceError(T("cli.device.err.no_hub_file", paths=listed(x for x in cands if x)))


def hub_file_of(a):
    """The connection file for a verb that takes `--state-dir` and the global `--hub-file`: the file that was named, else the Live Hub of the state folder, else (no state folder named) the
    foreground Hub's default file. A named place is never replaced by another one: a command that changes a device must not reach a different Hub than the one asked for."""
    from cli import hubfile
    named = getattr(a, "hub_file", None)
    if named and named != str(hubfile.DEFAULT):
        return Path(named)
    live = state_dir_for(a.state_dir) / "hub.json"
    chosen = a.state_dir or os.environ.get("EDGEWEAVE_STATE_DIR")
    return live if chosen or live.exists() else Path(hubfile.DEFAULT)


def node_name_for(key):
    try:
        bi = build_dir(key) / "build-info.json"
    except DeviceError:                      # 沒有板子包：沒建置過，用預設名
        return "epaper-1"
    if bi.exists():
        return json.loads(bi.read_text()).get("node_name") or "epaper-1"
    return "epaper-1"


async def _wake_verify(hub_file, name, timeout_s, hold_s):
    import asyncio
    from cli import hubfile
    info = hubfile.read(hub_file)
    c = await hubfile.tool_client(info)
    try:
        deadline = time.monotonic() + timeout_s
        node = None
        while time.monotonic() < deadline:
            node = c.find_node(name)
            if node is not None:
                break
            await asyncio.sleep(0.5)
        if node is None:
            raise DeviceError(T("cli.device.err.wake_pool", s="%.0f" % timeout_s, name=name))
        out = {"node": name, "node_id": node["node_id"], "boot_id": node.get("boot_id")}
        sleep_cap = next((x["id"] for x in node.get("caps", []) if x["kind"] == "node.sleep"), None)
        if sleep_cap and hold_s > 0:
            r = await c.rpc(node["node_id"], sleep_cap, "hold", {"seconds": hold_s}, timeout=10.0)
            out["hold"] = r
        return out
    finally:
        await c.close()


def wake(board, port_arg, wait_s, hold_s, hub_file_arg, say):
    """插著 USB 時主動喚醒：等序列埠出現（待命中會一直在；深睡中要等它先醒過一次進待命）→ 送魔術字 → Hub 驗證。"""
    key, info = board_info(board)
    deadline = time.monotonic() + max(0, wait_s)
    port = None
    while True:
        ports = list_ports()
        if port_arg:
            if any(same_port(p["path"], port_arg) for p in ports):
                port = port_arg
        else:
            try:
                port = pick_port(ports, info["mac_prefix"], info.get("usb_by_id"))
            except DeviceError:
                if time.monotonic() >= deadline:
                    raise
        if port:
            break
        if time.monotonic() >= deadline:
            raise DeviceError(T("cli.device.err.wake_port", s="%.0f" % wait_s))
        time.sleep(1.0)
    say(T("cli.device.wake.sending", port=port))
    send_wake(port)
    import asyncio
    return asyncio.run(_wake_verify(hub_file_for(hub_file_arg), node_name_for(key), max(10, wait_s), hold_s))


def state_dir_for(arg=None):
    if arg:
        return Path(arg).expanduser()
    if os.environ.get("EDGEWEAVE_STATE_DIR"):
        return Path(os.environ["EDGEWEAVE_STATE_DIR"])
    return Path.home() / ".local" / "state" / "edgeweave"


def project_name_for(key):
    """板子的 IDF 專案名（firmware/idf/<key>/CMakeLists.txt 的 project(...)）；映像的 esp_app_desc 會帶這個名字。"""
    text = (project_dir(key) / "CMakeLists.txt").read_text()
    m = re.search(r"^project\(([A-Za-z0-9_]+)\)", text, re.M)
    if not m:
        raise DeviceError(T("cli.device.err.no_project", key=key))
    return m.group(1)


def _guard_build_of(src, bi, drill):
    """映像的建置資訊（build-info.json）說它不是一般版本時的拒絕條件：救援映像永遠不公告成 OTA 更新；帶 --sdk-opt 的試驗建置只准 --drill。"""
    if bi.get("role") == "rescue":
        raise DeviceError(T("cli.device.err.pub_rescue", src=src))
    if bi.get("sdk_opts") and not drill:
        raise DeviceError(T("cli.device.err.pub_sdk_opt", opts=listed(bi["sdk_opts"])))


def ota_publish(image, version, state_dir, key="epd154g", drill=False, elf=None):
    """把映像公告到 <state>/firmware/latest-<board id>.json（一種板子一份）。預設映像取最近一次真值建置；假值建置拒絕公告。
    映像的 IDF 專案名要和這塊板子的專案相符，否則拒絕（不把 A 板的映像公告成 B 板的）。
    drill：演練公告（docs/metalio-ota-drill.md）——只有它能公告 tools/ota_drill.py 做的壞映像和帶 sdk_opts 的建置；版號必須是 drill-…，
    公告檔標 drill:true（Hub 看這個欄位才推演練版號，每個節點同一版號只推一次）；專案名不符也放行（情境 2 就是要讓節點拒絕它）。
    救援映像永遠不能公告。正式公告（沒有 drill）的規則不變。
    elf：這個映像的 ELF（符號檔）。沒給就找同一次建置的（映像旁邊同名或專案名的 .elf）；只有 ELF 的 sha256 對得上映像裡記的才存進 <state>/firmware/symbols/（hub/crashdecode.py），
    讓 Hub 之後能把這一版的當機位址解成函式與行號。找不到或對不上只警告（meta["symbols"] 說原因），不擋公告。"""
    from hub import crashdecode
    from hub.molt_release import MoltReleaseError, app_image_info, is_release_version, write_latest
    key, info = board_info(key)
    sd = state_dir_for(state_dir)
    bi = {}                          # 映像自己的建置資訊（build-info.json 對得上這個映像才算）；版號的唯一依據
    if image is None or version is None:
        bi_path = build_dir(key) / "build-info.json"
        if not bi_path.exists():
            raise DeviceError(T("cli.device.err.not_built", key=key))
        bi = json.loads(bi_path.read_text())
        if bi.get("values") != "real":
            raise DeviceError(T("cli.device.err.pub_fake"))
        _guard_build_of(T("cli.device.pub_latest"), bi, drill)
        if image is None:
            apps = sorted(build_dir(key).glob("edgeweave_*.bin"))
            if not apps:
                raise DeviceError(T("cli.device.err.pub_no_app"))
            image = str(apps[0])
    src = Path(image)
    if not src.exists():
        raise DeviceError(T("cli.device.err.pub_no_image", src=src))
    data = src.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if bi and bi.get("app_sha256") not in (None, sha):
        bi = {}                      # 明確給的映像不是最近一次建置的
        if version is None:
            raise DeviceError(T("cli.device.err.pub_which", src=src))
    if not bi:                       # 明確給了映像路徑：看映像旁邊的建置資訊（對得上 sha256 才算它的）
        side = src.parent / "build-info.json"
        if side.exists():
            try:
                cand = json.loads(side.read_text())
            except ValueError:
                cand = {}
            if cand.get("app_sha256") == sha:
                _guard_build_of(src, cand, drill)
                bi = cand
    own = bi.get("fw_version")       # 這個映像燒進去的版號（EW_FW_VERSION）：裝置開機後回報的就是它
    if version is None:
        version = own
    if not version:
        raise DeviceError(T("cli.device.err.pub_no_version"))
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", version):
        raise DeviceError(T("cli.device.err.fw_version"))
    if drill and not DRILL_VERSION.fullmatch(version):
        raise DeviceError(T("cli.device.err.pub_drill_name"))
    if not drill and version.startswith("drill-"):
        raise DeviceError(T("cli.device.err.pub_drill_flag"))
    if not drill:
        rebuild = "bin/weave device build %s --fw-version <X>" % key
        if own and own != version:
            raise DeviceError(T("cli.device.err.pub_differs", version=version, own=own, rebuild=rebuild))
        if not is_release_version(version):
            raise DeviceError(T("cli.device.err.pub_not_release", version=version, rebuild=rebuild))
    if Path(str(src) + ".drill.json").exists() and not drill:
        raise DeviceError(T("cli.device.err.pub_drill_image", src=src))
    try:
        got, built = app_image_info(data)
    except MoltReleaseError as e:
        raise DeviceError("%s: %s" % (src, e)) from None
    want = project_name_for(key)
    if got != want and not drill:
        raise DeviceError(T("cli.device.err.pub_project", got=got, key=key, want=want))
    meta = write_latest(sd / "firmware", version, data, info["board"], drill=drill)
    meta["project"] = got
    found = Path(elf) if elf else next((c for c in crashdecode.elf_candidates(src, got) if c.is_file()), None)
    meta["symbols"] = crashdecode.store_elf(sd / "firmware", data, found, info["board"], version)
    return meta


def symbols_text(sym):
    """公告後一行：符號檔（ELF）存了沒有。沒存的原因是警告，不是失敗（公告照常）。"""
    from hub import crashdecode
    if not sym:
        return T("cli.device.sym.none")
    if sym["state"] in ("stored", "exists"):
        return T("cli.device.sym.kept", sha=sym["sha256"], mb="%.1f" % (sym["size"] / 1048576.0),
                 state=T("cli.device.sym.exists") if sym["state"] == "exists" else T("cli.device.sym.new"), keep=crashdecode.SYMBOLS_KEEP)
    return T("cli.device.sym.warn", reason=sym["reason"])


def ota_status(state_dir):
    sd = state_dir_for(state_dir)
    fwdir = sd / "firmware"
    out = {"firmware_dir": str(fwdir), "latest": [], "legacy_unscoped": None, "nodes": []}
    for p in sorted(fwdir.glob("latest-*.json")) if fwdir.exists() else []:
        out["latest"].append(json.loads(p.read_text()))
    legacy = fwdir / "latest.json"
    if legacy.exists():
        d = json.loads(legacy.read_text())
        if not d.get("board"):
            out["legacy_unscoped"] = d
    for f in sorted(fwdir.glob("ota-status-*.json")) if fwdir.exists() else []:
        n = json.loads(f.read_text())
        n.update(ota_node_view(n, out["latest"]))
        if n["verdict"] == "rejected":                  # 被退回：把那段時間的當機紀錄（已解碼）連上，一句話說為什麼開機失敗（hub/firmware.py 記引用、cli/health.py 擁有措辭）
            from cli import health
            n["evidence"] = health.ota_failure(sd, n)
        out["nodes"].append(n)
    return out


OTA_IN_PROGRESS = ("downloading", "rebooting")
OTA_VERDICT_TEXT = {                              # verdict -> key of the catalog
    "up_to_date": "cli.device.ota.up_to_date",
    "update_pending": "cli.device.ota.update_pending",
    "differs": "cli.device.ota.differs",
    "downloading": "cli.device.ota.downloading",
    "rebooting": "cli.device.ota.rebooting",
    "waiting_battery": "cli.device.ota.waiting_battery",
    "waiting_user": "cli.device.ota.waiting_user",
    "cancelled": "cli.device.ota.cancelled",
    "rejected": "cli.device.ota.rejected",
    "failed": "cli.device.ota.failed",
    "skipped": "cli.device.ota.skipped",
    "unknown": "cli.device.ota.unknown",
}


def ota_verdict_text(n):
    """verdict 的白話（有些要帶公告的版號）。"""
    return T(OTA_VERDICT_TEXT[n["verdict"]], version=n.get("published") or T("cli.device.ota.the_announced"))


def ota_node_view(n, latest):
    """一個節點的真實狀況：它最後一次回報跑的版本 vs 這種板子現在公告的版本。Hub 的進度檔記的是「上次比對當下」的結論，
    之後換了公告它就過時了（例如公告 v0.2.7 之後還寫著 up_to_date），所以每次都重新比對，不照抄 state。"""
    from hub.molt_release import should_update
    by_board = {l.get("board"): l for l in latest}
    pub = by_board.get(n.get("board")) if n.get("board") else (latest[0] if len(latest) == 1 else None)
    running = n.get("version") or n.get("from")
    published = pub["version"] if pub else None
    state = n.get("state")
    if state in OTA_IN_PROGRESS:
        verdict = state
    elif running and published and running == published:
        verdict = "up_to_date"
    elif state in ("cancelled", "rejected") and n.get("to") == published:
        verdict = state                 # 取消、退回只對「那一個版本」算數：公告換了就重新比對（Hub 的 _blocked 同一條規則）
    elif state in ("failed", "skipped", "waiting_battery", "waiting_user"):
        verdict = state
    elif running and published:
        verdict = "update_pending" if (pub.get("drill") is True or should_update(running, published)) else "differs"
    else:
        verdict = "unknown"
    return {"running": running, "published": published, "verdict": verdict}


# ---------------------------------------------------------------- 遠端 log（sys.log）

LOG_MAX_LINES = 40          # 和契約 sys.log.tail、node_core 的上限一樣


class LogCursor:
    """讀遠端 log 的游標邏輯（純函式風格，沒有網路）：每次回覆進來，決定要印哪些行、要提醒什麼、下次帶什麼。
    節點的 sys.log 是環形緩衝（重開機後還留著上一次開機的尾巴）：after＝上次最後一行的序號、epoch＝緩衝的身分（重開機會換）。"""

    def __init__(self, tail=LOG_MAX_LINES, from_start=False):
        self.after = 0 if from_start else -1      # -1：先取最後 tail 行
        self.epoch = 0
        self.tail = max(1, min(int(tail), LOG_MAX_LINES))
        self.seen = False

    def args(self):
        return {"after": self.after, "epoch": self.epoch, "lines": self.tail if self.after < 0 else LOG_MAX_LINES}

    def feed(self, reply):
        """回 (要印的文字行, 提醒, 這次的緩衝還有沒有更新的行)。"""
        notes = []
        if reply.get("reset") and self.seen:
            notes.append(T("cli.device.log.rebooted"))
        if reply.get("dropped"):
            notes.append(T("cli.device.log.dropped", n=reply["dropped"]))
        out = [l["text"] for l in reply.get("lines", [])]
        self.after = reply["next"]
        self.epoch = reply["epoch"]
        self.seen = True
        return out, notes, bool(reply.get("more"))


def _log_cap(node):
    caps = [x for x in node.get("caps", []) if x["kind"] == "sys.log"]
    if not caps:
        raise DeviceError(T("cli.device.err.no_log", name=node["name"]))
    return caps[0]["id"]


HOLD_SECONDS = 60           # --wait 時每次 hold 請節點多醒著幾秒（上限 600，節點自己也有上限）
HOLD_REFRESH_S = 20.0       # --follow 期間每隔幾秒重新 hold 一次（要遠小於 HOLD_SECONDS）
HOLD_RELEASE_SECONDS = 1    # 放開＝把 hold 改成 1 秒：hold_until 是被覆蓋不是取最大，節點讀完就睡（契約沒有獨立的 release 方法）


class SleepHolder:
    """--wait 用：節點一出現就用 node.sleep.hold 留住它（深睡節點一輪只醒一下，慢了就睡回去）。
    只經 Hub 的 RPC，不碰序列埠。節點沒有 node.sleep 就什麼都不做（只等它出現）。"""

    def __init__(self, client, hold_s, refresh_s, note):
        self.c = client
        self.hold_s = max(1, min(int(hold_s), 600))
        self.refresh_s = refresh_s
        self.note = note
        self.boot_id = None
        self.at = None
        self.held = False

    @staticmethod
    def _cap(node):
        return next((x["id"] for x in node.get("caps", []) if x["kind"] == "node.sleep"), None)

    async def ensure(self, node):
        """新的一輪（boot_id 變了）或快到期就 hold；回傳 True＝這次真的送了 hold。"""
        cap = self._cap(node)
        if cap is None:
            return False
        fresh = node.get("boot_id") != self.boot_id
        if not fresh and time.monotonic() - self.at < self.refresh_s:
            return False
        try:
            r = await self.c.rpc(node["node_id"], cap, "hold", {"seconds": self.hold_s}, timeout=10.0)
        except Exception as e:  # noqa: BLE001 節點剛好睡了：下一輪再試，不要讓讀 log 整個失敗
            self.note(T("cli.device.hold.failed", error=e))
            return False
        if isinstance(r, dict) and r.get("ok") is False:
            self.note(T("cli.device.hold.refused", error=r.get("error")))
            return False
        self.boot_id = node.get("boot_id")
        self.at = time.monotonic()
        self.held = True
        if fresh:
            self.note(T("cli.device.hold.held", name=node["name"], s=self.hold_s))
        return True

    async def release(self, node_ref):
        if not self.held:
            return
        self.held = False
        node = self.c.find_node(node_ref)
        cap = self._cap(node) if node else None
        if cap is None:
            return                          # 節點已經不在線：hold 隨這一輪結束，沒有東西要放
        try:
            await self.c.rpc(node["node_id"], cap, "hold", {"seconds": HOLD_RELEASE_SECONDS}, timeout=5.0)
        except Exception:  # noqa: BLE001 放開是盡力而為
            pass


async def _wait_for_node(c, node_ref, wait_s, note, poll_s=0.1):
    """等節點出現在能力池（Hub 的目錄是訂閱推送的，這裡只是看本機副本）。逾時丟 DeviceError。"""
    import asyncio
    deadline = time.monotonic() + wait_s
    announced = False
    while True:
        node = c.find_node(node_ref)
        if node is not None:
            return node
        if time.monotonic() >= deadline:
            raise DeviceError(T("cli.device.err.not_seen", s="%g" % wait_s, name=node_ref))
        if not announced:
            note(T("cli.device.hold.waiting", name=node_ref, s="%g" % wait_s))
            announced = True
        await asyncio.sleep(poll_s)


async def read_log(hub_file, node_ref, follow, tail, from_start, interval, out, note, stop=None,
                   wait_s=0, hold_s=HOLD_SECONDS, hold_refresh_s=HOLD_REFRESH_S):
    """經 Hub 讀節點的 sys.log（不碰序列埠）。節點要醒著：深睡中 Hub 回 offline。
    follow：一直讀到被中斷；節點離線時只提醒一次、之後安靜地等它醒來。回傳印了幾行。
    wait_s > 0：節點不在能力池就等它出現（最多 wait_s 秒）；一出現先 node.sleep.hold 留住再讀，
    --follow 期間持續 hold（每次醒來都重新 hold），結束時放開。沒有 node.sleep 的節點只等它出現。"""
    import asyncio
    from cli import hubfile
    from hub.client import RpcError
    info = hubfile.read(hub_file)
    c = await hubfile.tool_client(info)
    cur = LogCursor(tail, from_start)
    printed, waiting = 0, False
    holder = SleepHolder(c, hold_s, hold_refresh_s, note) if wait_s > 0 else None
    deadline = time.monotonic() + wait_s
    try:
        if holder is not None:
            await _wait_for_node(c, node_ref, wait_s, note)
        while True:
            node = c.find_node(node_ref)
            try:
                if node is None:
                    raise RpcError("offline: " + T("cli.device.err.not_in_pool", name=node_ref))       # "offline" is what the code below looks for
                if holder is not None:
                    await holder.ensure(node)       # 先留住再讀：節點收到答覆後只多等 1 秒就睡
                reply = await c.rpc(node["node_id"], _log_cap(node), "tail", cur.args(), timeout=15.0)
            except RpcError as e:
                transient = str(e).startswith(("offline", "timeout"))
                if transient and holder is not None and not follow and time.monotonic() < deadline:
                    await asyncio.sleep(0.1)        # 一次性讀取：在 --wait 的時限內，節點剛好睡走就等下一次
                    continue
                if not transient or not follow:
                    raise DeviceError(T("cli.device.err.log", name=node_ref, error=e)) from None
                if not waiting:
                    note(T("cli.device.log.offline", name=node_ref))
                    waiting = True
                await asyncio.sleep(interval if holder is None else min(interval, 0.2))
                continue
            if waiting:
                note(T("cli.device.log.back"))
                waiting = False
            lines, notes, more = cur.feed(reply)
            for n in notes:
                note(n)
            for t in lines:
                out(t)
            printed += len(lines)
            if stop is not None and stop(printed):
                return printed
            if not follow and not (from_start and more):
                return printed
            if not more:
                await asyncio.sleep(interval)
    finally:
        try:
            if holder is not None:
                await holder.release(node_ref)
        finally:
            await c.close()


async def call_firmware(hub_file, node_ref, method, wait_s=0, hold_s=HOLD_SECONDS, undeclared=None):
    """經 Hub 呼叫節點的 sys.firmware 方法（status、rescue…，都不帶參數）；回覆多帶 node、node_id、boot_id。
    undeclared：節點沒宣告這個方法時要說的話；給了就在呼叫（與 hold）之前停下，什麼都不送。
    wait_s > 0：節點不在能力池就等它出現，一出現先 hold 住再呼叫（深睡節點一輪只醒一下）。"""
    from cli import hubfile
    from hub.client import RpcError
    info = hubfile.read(hub_file)
    c = await hubfile.tool_client(info)
    holder = SleepHolder(c, hold_s, HOLD_REFRESH_S, lambda t: None) if wait_s > 0 else None
    try:
        node = await _wait_for_node(c, node_ref, wait_s, lambda t: print("# " + t, file=sys.stderr, flush=True)) \
            if wait_s > 0 else c.find_node(node_ref)
        if node is None:
            raise DeviceError(T("cli.device.err.offline", name=node_ref))
        caps = [x for x in node.get("caps", []) if x["kind"] == "sys.firmware"]
        if not caps:
            raise DeviceError(T("cli.device.err.no_firmware", name=node_ref))
        if undeclared is not None and method not in (caps[0].get("methods") or ()):
            raise DeviceError(undeclared)
        if holder is not None:
            await holder.ensure(node)
        try:
            r = await c.rpc(node["node_id"], caps[0]["id"], method, {}, timeout=15.0)
        except RpcError as e:
            raise DeviceError(T("cli.device.err.firmware_call", name=node_ref, method=method, error=e)) from None
        r = dict(r)
        r.update(node=node["name"], node_id=node["node_id"], boot_id=node.get("boot_id"))
        return r
    finally:
        try:
            if holder is not None:
                await holder.release(node_ref)
        finally:
            await c.close()


async def call_debug(hub_file, node_ref, method, args, wait_s=0, hold_s=HOLD_SECONDS):
    """經 Hub 呼叫節點的 sys.debug 方法（status、enable、disable）；回覆多帶 node、node_id、boot_id。
    wait_s > 0：節點不在能力池就等它出現，一出現先 hold 住再呼叫（深睡節點一輪只醒一下）。"""
    from cli import hubfile
    from hub.client import RpcError
    info = hubfile.read(hub_file)
    c = await hubfile.tool_client(info)
    holder = SleepHolder(c, hold_s, HOLD_REFRESH_S, lambda t: None) if wait_s > 0 else None
    try:
        node = await _wait_for_node(c, node_ref, wait_s, lambda t: print("# " + t, file=sys.stderr, flush=True)) \
            if wait_s > 0 else c.find_node(node_ref)
        if node is None:
            raise DeviceError(T("cli.device.err.offline", name=node_ref))
        caps = [x for x in node.get("caps", []) if x["kind"] == "sys.debug"]
        if not caps:
            raise DeviceError(T("cli.device.err.no_debug", name=node_ref))
        if holder is not None:
            await holder.ensure(node)
        try:
            r = await c.rpc(node["node_id"], caps[0]["id"], method, args, timeout=15.0)
        except RpcError as e:
            raise DeviceError(T("cli.device.err.debug_call", name=node_ref, method=method, error=e)) from None
        r = dict(r)
        r.update(node=node["name"], node_id=node["node_id"], boot_id=node.get("boot_id"))
        return r
    finally:
        try:
            if holder is not None:
                await holder.release(node_ref)
        finally:
            await c.close()


def format_debug_status(r):
    if r.get("enabled"):
        head = T("cli.device.dbg.on_power") if r.get("on_power") else T("cli.device.dbg.on_battery", n=r.get("budget_left_min") or 0)
    else:
        head = T("cli.device.dbg.off", power=T("cli.device.dbg.power") if r.get("on_power") else T("cli.device.dbg.battery"))
    lines = [T("cli.device.dbg.line", name=r.get("node"), state=head)]
    if r.get("by"):
        lines.append(T("cli.device.dbg.by", who=r["by"], where=r.get("from") or "?"))
    return "\n".join(lines)


async def read_firmware_identity(hub_file, node_ref, wait_s=0, hold_s=HOLD_SECONDS):
    """經 Hub 呼叫節點的 sys.firmware.status：目前在哪個槽、發行版號、映像自己的版本字串、有沒有待確認、有沒有被回滾過。"""
    return await call_firmware(hub_file, node_ref, "status", wait_s, hold_s)


async def request_rescue(hub_file, node_ref, wait_s=0, hold_s=HOLD_SECONDS):
    """經 Hub 對節點呼叫 sys.firmware.rescue：節點先回覆，再把開機分區指到 factory（救援映像）並重開機。
    沒有 factory 映像的節點不宣告 rescue（舊韌體宣告了，但回 ok=false、not_supported）：兩種都說「沒有救援映像」，節點不重開機。"""
    none = T("cli.device.err.rescue_none", name=node_ref)
    r = await call_firmware(hub_file, node_ref, "rescue", wait_s, hold_s, undeclared=none)
    if not r.get("ok"):
        if str(r.get("error", "")).startswith("not_supported"):
            raise DeviceError(none)
        raise DeviceError(T("cli.device.err.rescue_refused", name=node_ref, error=r.get("error", T("cli.device.no_reason"))))
    return r


def format_firmware_identity(r):
    """一眼看出 OTA 有沒有生效：slot 是不是換了、version 是不是新的、有沒有被回滾。"""
    lines = [T("cli.device.fw.head", name=r["node"], boot=r.get("boot_id")),
             T("cli.device.fw.slot", slot=r.get("slot")),
             T("cli.device.fw.version", version=r.get("version")),
             T("cli.device.fw.image", image=r.get("image", T("cli.device.fw.no_image"))),
             T("cli.device.fw.pending", yes=T("cli.device.yes") if r.get("pending") else T("cli.device.no"))]
    if "rejected" in r:
        lines.append(T("cli.device.fw.rejected", yes=T("cli.device.yes") if r["rejected"] else T("cli.device.no")))
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI

def add_parser(sub):
    p = sub.add_parser("device", help=T("cli.device.h00"))
    ds = p.add_subparsers(dest="dev_cmd", required=True)

    def mk(name, help_):
        q = ds.add_parser(name, help=help_)
        q.add_argument("--json", action="store_true", default=__import__("argparse").SUPPRESS)
        return q
    q = mk("build", T("cli.device.h01"))
    q.add_argument("board", help=T("cli.device.h02", boards=board_names()))
    q.add_argument("--test-values", action="store_true", help=T("cli.device.h03"))
    q.add_argument("--env", default=None, help=env_help())
    q.add_argument("--fw-version", default=None, help=T("cli.device.h04"))
    q.add_argument("--sdk-opt", action="append", default=[], metavar="CONFIG_X=y",
                   help=T("cli.device.h05"))
    q.add_argument("--rescue", action="store_true",
                   help=T("cli.device.h06"))
    q = mk("wake", T("cli.device.h07"))
    q.add_argument("board", help=T("cli.device.h02", boards=board_names()))
    q.add_argument("--port", default=None, help=T("cli.device.h09"))
    q.add_argument("--wait", type=int, default=90, help=T("cli.device.h10"))
    q.add_argument("--hold", type=int, default=120, help=T("cli.device.h11"))
    q.add_argument("--hub-file", default=None, help=T("cli.device.h12"))
    q = mk("ota", T("cli.device.h13"))
    os_ = q.add_subparsers(dest="ota_cmd", required=True)
    qq = os_.add_parser("publish", help=T("cli.device.h14"))
    qq.add_argument("--json", action="store_true", default=__import__("argparse").SUPPRESS)
    qq.add_argument("--board", default="epd154g", help=T("cli.device.h15", boards=board_names()))
    qq.add_argument("--image", default=None, help=T("cli.device.h16"))
    qq.add_argument("--version", default=None, help=T("cli.device.h17"))
    qq.add_argument("--drill", action="store_true",
                    help=T("cli.device.h18"))
    qq.add_argument("--from-github", default=None, metavar="OWNER/REPO",
                    help=T("cli.device.h19"))
    qq.add_argument("--tag", default=None, help=T("cli.device.h20"))
    qq.add_argument("--asset-suffix", default=".bin", help=T("cli.device.h21"))
    qq.add_argument("--elf", default=None, help=T("cli.device.h_elf"))
    qq.add_argument("--state-dir", default=None, help=T("cli.device.h22"))
    qq = os_.add_parser("status", help=T("cli.device.h23"))
    qq.add_argument("--json", action="store_true", default=__import__("argparse").SUPPRESS)
    qq.add_argument("--state-dir", default=None, help=T("cli.device.h22"))
    q = mk("log", T("cli.device.h25"))
    q.add_argument("node", help=T("cli.device.h26"))
    q.add_argument("--follow", "-f", action="store_true", help=T("cli.device.h27"))
    q.add_argument("--lines", "-n", type=int, default=LOG_MAX_LINES, help=T("cli.device.h28", n=LOG_MAX_LINES))
    q.add_argument("--all", action="store_true", help=T("cli.device.h29"))
    q.add_argument("--interval", type=float, default=1.5, help=T("cli.device.h30"))
    q.add_argument("--wait", type=float, default=0, metavar=T("cli.device.h31"),
                   help=T("cli.device.h32"))
    q.add_argument("--hub-file", default=None, help=T("cli.device.h12"))
    q.add_argument("--session", nargs="?", const="latest", default=None, metavar="KEY",
                   help=T("cli.device.h_session"))
    q.add_argument("--state-dir", default=None, help=T("cli.device.h22"))
    q = mk("debug", T("cli.device.h_debug"))
    q.add_argument("node", help=T("cli.device.h26"))
    q.add_argument("action", choices=["on", "off", "status"], help=T("cli.device.h_debug_action"))
    q.add_argument("--minutes", type=int, default=None, metavar="N", help=T("cli.device.h_debug_minutes"))
    q.add_argument("--wait", type=float, default=0, metavar=T("cli.device.h31"), help=T("cli.device.h32"))
    q.add_argument("--hub-file", default=None, help=T("cli.device.h12"))
    q = mk("usb", T("cli.usb.help"))
    from cli import usbdev as _usbdev
    _usbdev.add_arguments(q)
    q = mk("timeline", T("cli.device.h34"))
    from cli import timeline as _timeline
    _timeline.add_arguments(q)
    q = mk("health", T("cli.device.h35"))
    from cli import health as _health
    _health.add_arguments(q)
    q = mk("fw", T("cli.device.h36"))
    q.add_argument("node", help=T("cli.device.h26"))
    q.add_argument("--wait", type=float, default=0, metavar=T("cli.device.h31"), help=T("cli.device.h39"))
    q.add_argument("--hub-file", default=None, help=T("cli.device.h12"))
    q = mk("rescue", T("cli.device.h41"))
    q.add_argument("node", help=T("cli.device.h26"))
    q.add_argument("--wait", type=float, default=0, metavar=T("cli.device.h31"), help=T("cli.device.h44"))
    q.add_argument("--hub-file", default=None, help=T("cli.device.h12"))
    q = mk("reboot", T("cli.reboot.help"))
    from cli import reboot as _reboot
    _reboot.add_arguments(q)
    q = mk("ops", T("cli.ops.help"))
    from cli import ops as _ops
    _ops.add_arguments(q)
    q = mk("diagnose", T("cli.diag.help"))
    from cli import diagnose as _diagnose
    _diagnose.add_arguments(q)
    mk("doctor", T("cli.device.h46"))
    mk("ports", T("cli.device.h47"))
    for name, h in (("backup", T("cli.device.h48")), ("flash", T("cli.device.h49")),
                    ("restore", T("cli.device.h50"))):
        q = mk(name, h)
        q.add_argument("board", help=T("cli.device.h02", boards=board_names()))
        q.add_argument("--port", default=None, help=T("cli.device.h52"))
        q.add_argument("--wait", type=int, default=1800, help=T("cli.device.h53"))
        q.add_argument("--execute", action="store_true", help=T("cli.device.h54"))
        if name == "flash":
            q.add_argument("--rescue", action="store_true",
                           help=T("cli.device.h55"))
        if name != "backup":
            q.add_argument("--backup", required=True, help=T("cli.device.h56"))
        else:
            q.add_argument("--out", default=str(ROOT / "out" / "backups"), help=T("cli.device.h57"))
    return p


def run(a):
    if a.dev_cmd == "timeline":           # 只讀 trace 檔：不需要 Report（不寫 out/logs）
        from cli import timeline
        return timeline.run(a, state_dir_for(a.state_dir))
    if a.dev_cmd == "health":
        from cli import health
        return health.run(a, state_dir_for(a.state_dir))
    if a.dev_cmd == "ops":
        from cli import ops
        return ops.run(a, state_dir_for(a.state_dir))
    if a.dev_cmd == "diagnose":
        from cli import diagnose
        return diagnose.run(a, state_dir_for(a.state_dir))
    if a.dev_cmd == "reboot":
        from cli import reboot
        return reboot.run(a)
    if a.dev_cmd == "usb":
        from cli import usbdev
        return usbdev.run(a, list_ports)
    from cli.report import Report, die
    rep = Report("device-" + a.dev_cmd, getattr(a, "json", False))
    try:
        if a.dev_cmd == "wake":
            r = wake(a.board, a.port, a.wait, a.hold, a.hub_file, rep.say)
            rep.data.update(r)
            rep.say(T("cli.device.wake.done", name=r["node"], id="0x%016x" % r["node_id"], boot=r["boot_id"]))
            return rep.finish()
        if a.dev_cmd == "log" and getattr(a, "session", None) is not None:
            from hub import debuglog
            state_dir = state_dir_for(getattr(a, "state_dir", None))
            rows = debuglog.read_sessions(state_dir, a.node)
            if not rows:
                raise DeviceError(T("cli.device.err.no_sessions", name=a.node, path=state_dir))
            want = a.session
            row = rows[-1] if want == "latest" else next((r for r in rows if r["key"] == want), None)
            if row is None:
                raise DeviceError(T("cli.device.err.no_session", key=want, keys=listed(r["key"] for r in rows)))
            lines = debuglog.read_log(state_dir, a.node, row["key"])
            if lines is None:
                raise DeviceError(T("cli.device.err.session_gone", key=row["key"]))
            print("=== debug %s boot=%s lines=%d ===" % (row["key"], row.get("boot"), len(lines)), flush=True)
            for t in lines:
                print(t, flush=True)
            return 0
        if a.dev_cmd == "log":
            import asyncio
            import sys as _sys

            def out(t):
                print(t, flush=True)

            def note(t):
                print("# " + t, file=_sys.stderr, flush=True)
            try:
                n = asyncio.run(read_log(hub_file_for(a.hub_file), a.node, a.follow, a.lines, a.all, a.interval, out, note,
                                      wait_s=a.wait))
            except KeyboardInterrupt:
                return 0
            except Exception as e:  # noqa: BLE001 NoHub 之類
                if isinstance(e, DeviceError):
                    raise
                raise DeviceError(str(e)) from None
            if not a.follow:
                note(T("cli.device.log.lines", n=n))
            return 0
        if a.dev_cmd == "debug":
            import asyncio
            import getpass
            who = getpass.getuser()
            try:
                if a.action == "on":
                    args = {"by": who, "from": "cli"}
                    if a.minutes is not None:
                        args["minutes"] = a.minutes
                    r = asyncio.run(call_debug(hub_file_for(a.hub_file), a.node, "enable", args, wait_s=a.wait))
                    if not r.get("ok"):
                        raise DeviceError(T("cli.device.err.debug_on", name=a.node, error=r.get("error", T("cli.device.no_reason"))))
                    rep.data.update(r)
                    rep.say(T("cli.device.dbg.turned_on", name=r["node"], n=r.get("budget_left_min") or 0, who=who))
                elif a.action == "off":
                    r = asyncio.run(call_debug(hub_file_for(a.hub_file), a.node, "disable", {"by": who, "from": "cli"}, wait_s=a.wait))
                    if not r.get("ok"):
                        raise DeviceError(T("cli.device.err.debug_off", name=a.node, error=r.get("error", T("cli.device.no_reason"))))
                    rep.data.update(r)
                    rep.say(T("cli.device.dbg.turned_off", name=r["node"], who=who))
                else:
                    r = asyncio.run(call_debug(hub_file_for(a.hub_file), a.node, "status", {}, wait_s=a.wait))
                    rep.data.update(r)
                    rep.say(format_debug_status(r))
            except Exception as e:  # noqa: BLE001 NoHub 之類
                if isinstance(e, DeviceError):
                    raise
                raise DeviceError(str(e)) from None
            return rep.finish()
        if a.dev_cmd == "fw":
            import asyncio
            try:
                r = asyncio.run(read_firmware_identity(hub_file_for(a.hub_file), a.node, wait_s=a.wait))
            except Exception as e:  # noqa: BLE001 NoHub 之類
                if isinstance(e, DeviceError):
                    raise
                raise DeviceError(str(e)) from None
            rep.data.update(r)
            rep.say(format_firmware_identity(r))
            return rep.finish()
        if a.dev_cmd == "rescue":
            import asyncio
            try:
                r = asyncio.run(request_rescue(hub_file_for(a.hub_file), a.node, wait_s=a.wait))
            except Exception as e:  # noqa: BLE001 NoHub 之類
                if isinstance(e, DeviceError):
                    raise
                raise DeviceError(str(e)) from None
            rep.data.update(r)
            rep.say(T("cli.device.rescue.done", name=r["node"]))
            rep.say(T("cli.device.rescue.next", name=r["node"]))
            return rep.finish()
        if a.dev_cmd == "ota":
            if a.ota_cmd == "publish":
                if a.from_github:
                    from hub.molt_release import publish_from_github
                    bkey, binfo = board_info(a.board)
                    r = publish_from_github(a.from_github, state_dir_for(a.state_dir), binfo["board"], tag=a.tag,
                                            asset_suffix=a.asset_suffix, project=project_name_for(bkey), elf=a.elf)
                else:
                    r = ota_publish(a.image, a.version, a.state_dir, a.board, drill=a.drill, elf=a.elf)
                rep.data.update(r)
                if r.get("drill"):
                    rep.say(T("cli.device.pub.drill", board=r["board"]))
                rep.say(T("cli.device.pub.done", version=r["version"], board=r["board"], n=r["size"], sha=r["sha256"][:16]))
                rep.say(symbols_text(r.get("symbols")))
            else:
                r = ota_status(a.state_dir)
                rep.data.update(r)
                for l in r["latest"]:
                    rep.say(T("cli.device.ota.latest", board=l.get("board"), version=l["version"], n=l["size"]))
                if not r["latest"]:
                    rep.say(T("cli.device.ota.no_latest"))
                if r["legacy_unscoped"]:
                    rep.say(T("cli.device.ota.legacy"))
                for n in r["nodes"]:
                    progress = T("cli.device.ota.progress", got=n.get("received"), total=n.get("total")) if n["verdict"] in OTA_IN_PROGRESS else ""
                    rep.say(T("cli.device.ota.node", name=n.get("node"), running=n.get("running") or "?", published=n.get("published") or T("cli.device.ota.none"),
                              verdict=ota_verdict_text(n)) + progress)
                    if n.get("error") and n["verdict"] in ("failed", "skipped", "waiting_battery", "waiting_user"):
                        rep.say("    %s" % n["error"])
                    if n.get("evidence"):
                        rep.say("    %s" % n["evidence"]["sentence"])
                        if n["evidence"]["keys"]:
                            rep.say(T("cli.device.ota.evidence", keys=listed(n["evidence"]["keys"]), name=n.get("node")))
                        if n["evidence"].get("trial_keys"):
                            rep.say(T("cli.device.ota.trial_log", keys=listed(n["evidence"]["trial_keys"]), name=n.get("node")))
            return rep.finish()
        if a.dev_cmd == "build":
            r = build(a.board, a.test_values, a.env, fw_version=a.fw_version, sdk_opts=a.sdk_opt, rescue=a.rescue)
            rep.data.update(r)
            if r["ok"]:
                rep.say(T("cli.device.build.ok", board=r["board"], rescue=T("cli.device.build.rescue") if a.rescue else "", values=r["values"]))
                rep.say(T("cli.device.build.size", app=r["app_bytes"], slot=r["slot_bytes"], free=r["free_bytes"], percent=r["free_percent"]))
                rep.say(T("cli.device.build.image", path=r["build_dir"]))
                if r["values"] == "test":
                    rep.say(T("cli.device.build.fake"))
            else:
                rep.fail(T("cli.device.build.failed", log=r["log"]))
                for e in r.get("errors", []):
                    rep.say("  " + e)
            return rep.finish()
        if a.dev_cmd == "doctor":
            label = {"ok": T("cli.device.doc.mark_ok"), "warn": T("cli.device.doc.mark_warn"), "missing": T("cli.device.doc.mark_missing")}
            items = doctor_checks()
            for name, st, text, fix in items:
                rep.say(T("cli.device.doc.line", mark=label[st], name=name, text=text, fix=("  → " + fix) if st != "ok" and fix else ""))
                if st == "missing":
                    rep.ok = False
            rep.data["checks"] = [{"name": n, "status": s, "detail": t, "fix": f} for n, s, t, f in items]
            return rep.finish()
        if a.dev_cmd == "ports":
            ports = list_ports()
            rep.data["ports"] = ports
            rep.say(T("cli.device.ports.n", n=len(ports)) if ports else T("cli.device.ports.none"))
            for p in ports:
                rep.say("  %s %s" % (p["path"], p.get("by_id", "")))
            return rep.finish()
        key, info = board_info(a.board)
        port = a.port or "<PORT>"

        def plan_with(planned_port):
            if a.dev_cmd == "backup":
                s, first = backup_plan(key, planned_port, a.out)
                return s, {}, [], first
            if a.dev_cmd == "flash":
                s, extra, problems = flash_plan(key, planned_port, a.backup, rescue=getattr(a, "rescue", False))
                return s, extra, problems, None
            s, extra, problems = restore_plan(key, planned_port, a.backup)
            return s, extra, problems, None
        problems = []
        steps, extra, problems, first = plan_with(port)
        rep.data.update(extra)
        rep.say(T("cli.device.plan.head", what=T("cli.device.plan.execute") if a.execute else T("cli.device.plan.plan"), command=a.dev_cmd, board=key))
        for i, (title, cmd) in enumerate(steps, 1):
            rep.say("%d. %s" % (i, title))
            if cmd:
                rep.say("   $ " + " ".join(shlex.quote(c) for c in cmd))
        rep.data["steps"] = [{"title": t, "command": c} for t, c in steps]
        rep.data["executed"] = False
        rep.data["blocked_by"] = problems
        for pr in problems:
            rep.say(T("cli.device.plan.blocked", why=pr))
        if not a.execute:
            return rep.finish()
        if problems:
            rep.fail(T("cli.device.plan.refused"))
            return rep.finish()
        # 條件都滿足才等板子：先等醒來出現序列埠並自動進下載模式（全程免按鍵；已經在下載模式就直接用），
        # 再用真正的序列埠重建一次步驟才執行（顯示的計畫不變，只是 port 換成真的）。
        port = wait_and_enter_download(info, a.port, info["mac_prefix"], getattr(a, "wait", 1800),
                                       rep.log_path.with_suffix(".sync.log"), rep.say)
        rep.data["port"] = port
        steps, extra, problems, first = plan_with(port)
        rep.data.update(extra)
        if problems:
            rep.fail(T("cli.device.plan.changed"))
            return rep.finish()
        Path(getattr(a, "out", ROOT / "out" / "backups")).mkdir(parents=True, exist_ok=True)
        if a.dev_cmd == "backup":
            private_file(first)
        cwd = build_dir(key, rescue=getattr(a, "rescue", False)) if a.dev_cmd == "flash" else ROOT
        res = run_steps(steps, cwd, rep.log_path.with_suffix(".esptool.log"), info["mac_prefix"], info["flash_bytes"])
        rep.data["executed"] = True
        rep.data["results"] = [{"step": t, "result": r} for t, r in res]
        if any(r not in (0, "manual") for _, r in res):
            rep.fail(T("cli.device.plan.failed", log=rep.log_path.with_suffix(".esptool.log")))
        elif a.dev_cmd == "backup":
            meta = finish_backup(first, info["flash_bytes"])
            rep.say(T("cli.device.backup.ok", path=first, sha=meta["sha256"][:16]))
            rep.data.update(backup=str(first), **meta)
        return rep.finish()
    except DeviceError as e:
        return die(str(e), rep.as_json, 1)
