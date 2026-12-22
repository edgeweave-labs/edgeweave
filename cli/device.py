"""weave device：節點韌體的建置與真機操作（SPEC-P3）。真機階段也只經過這裡，不直接用 esptool／idf.py flash。

  build <board>     建置韌體（ESP-IDF）。Wi-Fi、Hub 位址、節點名稱與金鑰從 secrets 檔讀（--test-values 用假值）。
  doctor            環境檢查：IDF 版本、工具鏈、序列埠權限、secrets 檔（只看有沒有、欄位齊不齊，不印值）。
  ports             列出看得到的序列埠（只列名稱，不開啟）。
  timeline <節點>   讀 Hub 的 trace 檔，印節點的來去時間線與空窗（cli/timeline.py）。
  health <節點>     這段時間重開機幾次、為什麼、最近一次異常前的 log、已連續開機多久（cli/health.py）。
  reboot <節點>     經 Hub 請裝置重開機（sys.firmware.restart），等它回來並用開機序號／log epoch 證明（cli/reboot.py）。
  ops <節點>        CLI 與工作台對這台裝置做過的操作（Hub 記的 ops.jsonl；cli/ops.py）。
  diagnose <節點>   把上面這些加上裝置 log、畫面、操作紀錄收成一個資料夾，第一行是結論（cli/diagnose.py）；只讀。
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
        return "%s（免按鍵；已在真機驗證 hard reset 會正常開機不斷電）" % what
    return "%s（免按鍵；這塊板子真機驗證過 hard_reset 會停在 ROM 下載模式，所以改用 %s 才會正常開機）" % (what, mode)


def same_port(a, b):
    """兩條路徑是不是同一個序列埠：--port 常給 /dev/serial/by-id/... 符號連結，list_ports() 回的是真實路徑，所以比真實路徑。"""
    return os.path.realpath(a) == os.path.realpath(b)


def board_names():
    """板子清單（--help 與錯誤訊息用）：從 BOARDS 產生，加新板子不用改說明文字。"""
    return "、".join(BOARDS)


def env_help():
    return "secrets 檔路徑（預設按板子分流：%s）" % "、".join("%s 用 %s" % (k, v.get("env", SECRETS.name)) for k, v in BOARDS.items())


class DeviceError(Exception):
    pass


# ---------------------------------------------------------------- 路徑與環境

def board_info(name):
    for k, v in BOARDS.items():
        if name in (k, v["board"]):
            return k, v
    raise DeviceError("不認得的板子「%s」。目前有：%s" % (name, "、".join(BOARDS)))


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
    raise DeviceError("沒有 %s 的板子包（board.toml 的 id 是 %s、有 idf/ 資料夾）：把它的資料夾加進 `boards` 設定（weave config set boards <資料夾>）" % (key, want))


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
        raise DeviceError("板子包 %s 沒有 SDK（deps/edgeweave-sdk 還沒簽出）：在那個資料夾跑 `git submodule update --init --recursive`" % pack)
    return sdk


def check_rescue_size(app_bytes):
    """救援映像要放得進 factory（RESCUE_MAX_BYTES）；超過就是建置有問題（不該把系統層或字型帶進來）。"""
    if app_bytes > RESCUE_MAX_BYTES:
        raise DeviceError("救援映像 %d bytes，放不進 factory 分區（上限 %d bytes）：救援映像不該帶 runtime、字型、系統層" % (app_bytes, RESCUE_MAX_BYTES))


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
        raise DeviceError("%s 缺少欄位：%s（範例見 config/edgeweave.env.example）" % (path, "、".join(missing)))
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", env["EDGEWEAVE_NODE_NAME"]):
        raise DeviceError("EDGEWEAVE_NODE_NAME 只能是 1–32 個英數字、. _ -")
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", env["EDGEWEAVE_HUB_HOST"]):
        raise DeviceError("EDGEWEAVE_HUB_HOST 要是 IP 位址或主機名稱")
    if not env["EDGEWEAVE_HUB_PORT"].isdigit() or not 0 < int(env["EDGEWEAVE_HUB_PORT"]) < 65536:
        raise DeviceError("EDGEWEAVE_HUB_PORT 要是 1–65535")
    if not 1 <= len(env["EDGEWEAVE_WIFI_SSID"].encode()) <= 32 or not 8 <= len(env["EDGEWEAVE_WIFI_PASSWORD"].encode()) <= 63:
        if not test_values or len(env["EDGEWEAVE_WIFI_SSID"]) == 0:
            raise DeviceError("Wi-Fi 名稱要 1–32 bytes、密碼要 8–63 bytes")
    try:
        key = auth.parse_key(env["EDGEWEAVE_NODE_KEY"], "EDGEWEAVE_NODE_KEY")
    except auth.AuthError as e:
        raise DeviceError(str(e)) from None
    if not test_values and key == bytes(len(key)):
        raise DeviceError("EDGEWEAVE_NODE_KEY 還是範例裡的全 0：用 `openssl rand -hex 32` 產生一把")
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
            raise DeviceError("--sdk-opt 要寫成 CONFIG_名字=y（或 n、數字、\"字串\"），收到：%r" % (o,))
    return list(opts)


def build(board, test_values, env_path=None, log_dir=None, fw_version=None, sdk_opts=(), rescue=False):
    """回傳 dict（ok、size、free…）。完整輸出在 log 檔。sdk_opts：額外的 sdkconfig 選項（例如 CONFIG_EW_EPD_BENCH=y，試驗用的程式），
    寫進建置目錄的 sdkconfig.overlay 疊在專案的 sdkconfig.defaults 之後；用了它的映像在 build-info.json 標出 sdk_opts。
    rescue：建 factory 救援映像（CONFIG_EW_RESCUE_IMAGE=y，建置目錄另一個，build-info.json 標 role: rescue，大小要放得進 factory；
    預設版號 v0.0.0-rescue：比任何正式版都舊，Hub 才會把公告的版本推給它）。"""
    key, info = board_info(board)
    if rescue:
        if not info.get("rescue"):
            raise DeviceError("板子 %s 沒有救援映像（只有有 factory 分區並做了救援畫面的板子：metalio）" % key)
        sdk_opts = list(sdk_opts) + ["CONFIG_EW_RESCUE_IMAGE=y"]
        fw_version = fw_version or "v0.0.0-rescue"
    sdk_opts = check_sdk_opts(sdk_opts)
    v = load_values(test_values, env_path or (None if test_values else default_env(key)))   # --test-values 不需要 secrets 檔（這塊板子還沒有自己的 secrets 檔）
    project = project_dir(key)
    pack = project.parent
    sdk = sdk_of(pack)                                   # 板子包釘住的 SDK：契約標頭、板子標頭、內嵌 runtime、CMake 的來源全部用它，不用平台的
    fw_version = fw_version or os.environ.get("EDGEWEAVE_FW_VERSION") or default_fw_version(pack)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", fw_version):
        raise DeviceError("韌體版本只能是 1–40 個英數字、. _ -")
    if not idf_dir().joinpath("export.sh").exists():
        raise DeviceError("找不到 ESP-IDF %s（%s）。執行電子紙專案的 scripts/bootstrap-idf.sh 安裝（會下載數 GB）。" % (IDF_VERSION, idf_dir()))
    root = devboards.build_root(key, pack)
    out = build_dir(key, rescue)
    differs = bool(devboards.git_head(sdk) and devboards.git_head(SDK_ROOT) and devboards.git_head(sdk) != devboards.git_head(SDK_ROOT))
    if differs:                                          # 不擋：板子包釘的版本就是它要的版本
        from cli.lang import T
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
        raise DeviceError("板子包的 SDK（%s）make gen rt_embed.c 失敗：%s%s" % (sdk, r.stdout[-300:], r.stderr[-300:]))
    # 節點韌體的 profile：有 node.toml 的板子包用它產生韌體板子標頭（board.toml 含韌體做不到的種類，
    # 例如啟動器板的 sys.launcher，gen_board.py 會拒絕）。verdict 閘門照舊看 board.toml。
    profile = pack / "node.toml" if (pack / "node.toml").is_file() else pack / "board.toml"
    r = subprocess.run([sys.executable, str(sdk / "firmware" / "tools" / "gen_board.py"), str(profile), str(gen / ("board_%s.h" % key))],
                       cwd=pack, capture_output=True, text=True, env=sdk_env)
    if r.returncode != 0:
        raise DeviceError("產生板子標頭失敗：" + (r.stderr or r.stdout)[-300:])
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
        out.append(("ESP-IDF", "ok" if tag == IDF_VERSION else "missing", "%s（%s）" % (d, tag or "不是 tag"),
                    "bash ~/Projects/esp32-s3-epaper-1.54/scripts/bootstrap-idf.sh（會下載數 GB）"))
    else:
        out.append(("ESP-IDF", "missing", "%s 不存在" % d, "bash ~/Projects/esp32-s3-epaper-1.54/scripts/bootstrap-idf.sh（會下載數 GB）"))
    tools = Path.home() / ".espressif" / "tools"
    for name, exe in (("xtensa 工具鏈", "xtensa-esp-elf"), ("cmake", "cmake"), ("ninja", "ninja")):
        base = tools / exe
        found = None
        if base.is_dir():
            for p in base.rglob("*"):
                if p.is_file() and p.name in ("xtensa-esp32s3-elf-gcc", "cmake", "ninja") and os.access(p, os.X_OK):
                    found = p
                    break
        out.append((name, "ok" if found else "missing", str(found) if found else "~/.espressif/tools/%s 裡找不到可執行的檔案" % exe,
                    "python %s/tools/idf_tools.py install %s（裝在 ~/.espressif，不用 sudo）" % (d, exe)))
    esptool = Path.home() / ".espressif" / "python_env"
    out.append(("IDF 的 python 環境", "ok" if esptool.is_dir() and any(esptool.iterdir()) else "missing", str(esptool),
                "%s/install.sh esp32s3" % d))
    ports = list_ports()
    if ports:
        bad = [p for p in ports if not os.access(p["path"], os.R_OK | os.W_OK)]
        out.append(("序列埠", "warn" if bad else "ok", "%d 個：%s" % (len(ports), "、".join(p["path"] + ("（沒有讀寫權限）" if p in bad else "") for p in ports)),
                    "把使用者加進 dialout／uucp 群組（需要人來做，不要自己 sudo）"))
    else:
        out.append(("序列埠", "warn", "目前沒有任何 /dev/ttyACM*、/dev/ttyUSB*（沒有接板子；A 段正常）", "B 段把電子紙用 USB 接上"))
    for bkey, binfo in BOARDS.items():
        sec = SECRETS_DIR / binfo.get("env", SECRETS.name)
        if not sec.exists():
            out.append(("secrets 檔（%s）" % bkey, "warn", "%s 不存在（A 段用 --test-values 的假值建置，不需要它）" % sec,
                        "B 段前：複製 config/edgeweave.env.example 過去、填好、chmod 600"))
            continue
        mode = sec.stat().st_mode & 0o777
        try:
            from hub import auth
            env = auth.load_env(sec, require_private=False)
            missing = [k for k in REQUIRED_FIELDS if not env.get(k)]
        except Exception as e:  # noqa: BLE001
            env, missing = {}, ["（讀不了：%s）" % e]
        if mode & 0o077:
            out.append(("secrets 檔（%s）" % bkey, "missing", "%s 權限 %o 太寬" % (sec, mode), "chmod 600 %s" % sec))
        elif missing:
            out.append(("secrets 檔（%s）" % bkey, "missing", "%s 缺欄位：%s" % (sec, "、".join(missing)), "照 config/edgeweave.env.example 補上"))
        else:
            out.append(("secrets 檔（%s）" % bkey, "ok", "%s（權限 %o，欄位齊全；值不顯示）" % (sec, mode), ""))
    out.append(("假值建置檔", "ok" if TEST_ENV.exists() else "missing", str(TEST_ENV), "git checkout config/test-build.env"))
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
        out.append(("最近一次建置", "ok", "%s，值＝%s，%s" % (m["board"], m["values"], m["built_at"]),
                    ""))
    else:
        out.append(("最近一次建置", "warn", "還沒建過", "bin/weave device build <板子> --test-values"))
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
        raise DeviceError("看到多個像這塊板的序列埠（%s），請用 --port 指明是哪一個" % "、".join(matched))
    with_id = [p["path"] for p in ports if p.get("by_id")]
    if len(ports) == 1 and not with_id:
        return ports[0]["path"]                    # 沒有任何序號資訊：只有一個埠就用它（身分後面 chip_id 會再驗）
    if with_id:
        raise DeviceError("看到的序列埠都不是這塊板（要找 MAC 前綴 %s）：%s" %
                          (mac_prefix, "、".join(with_id)))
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
            say("看到序列埠 %s，試著連進下載模式…" % cand)
            mac = read_mac_via_esptool(info, cand, log_path)
            if mac is not None and mac.startswith(mac_prefix.lower()):
                say("已在下載模式（MAC %s）" % mac)
                return cand
            if mac is not None:
                raise DeviceError("抓到的是別的板子（MAC %s，前綴不是 %s），不敢動：換 --port 指明" % (mac, mac_prefix))
            tried.add(real)                       # 沒連上（可能剛好睡著）：繼續等下一次醒來
        now = time.monotonic()
        if now >= deadline:
            raise DeviceError("等了 %.0f 秒沒看到板子：USB 線接著嗎（充電線不行要有傳輸）？板子在深睡約 15–30 分鐘醒一次" % timeout_s)
        if now - last_say >= 120:
            say("等板子醒來出現序列埠…（深睡中 USB 不會出現）")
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


def backup_plan(key, port, out_dir):
    """備份整顆 flash：先確認身分（chip_id），讀兩次、雜湊要一樣，才算備份驗證過。回傳 (步驟清單, 備份檔路徑)。"""
    info = BOARDS[key]
    out_dir = Path(out_dir)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    a, b = out_dir / ("%s-%s-a.bin" % (key, stamp)), out_dir / ("%s-%s-b.bin" % (key, stamp))
    n = "0x%x" % info["flash_bytes"]
    size = "0x%x" % info["flash_bytes"]
    steps = [
        ("確認身分（唯讀；MAC 前綴要是 %s）" % info["mac_prefix"], esptool(info, port, "chip_id")),
        ("確認 flash 大小（唯讀；要是 %s＝%d bytes，板子拿錯就停）" % (size, info["flash_bytes"]),
         esptool(info, port, "flash_id")),
        ("讀整顆 flash（第一次）→ %s" % a, esptool(info, port, "read_flash", "0x0", n, str(a))),
        ("讀整顆 flash（第二次）→ %s" % b, esptool(info, port, "read_flash", "0x0", n, str(b))),
        ("比對兩份的 sha256 與大小（%d bytes）、檢查分區表魔數 0xAA50 在 0x8000，通過才寫 <備份>.json（verified＝true）" % info["flash_bytes"], None),
        (reboot_title(info, "重開機回到 app"),
         esptool(info, port, "chip_id", after=reset_after(info))),
    ]
    return steps, a


def verify_backup_manifest(path):
    """備份檔旁邊的 .json 必須存在、verified 為真、sha256 與大小對得上，回傳 manifest。"""
    p = Path(path)
    m = p.with_suffix(".json")
    if not p.exists() or not m.exists():
        raise DeviceError("沒有已驗證的備份：找不到 %s 或它旁邊的 %s。先 `weave device backup --execute`。" % (p, m.name))
    meta = json.loads(m.read_text())
    if not meta.get("verified") or meta.get("sha256") != sha256_file(p) or meta.get("size") != p.stat().st_size:
        raise DeviceError("備份 %s 沒有通過驗證（verified／sha256／大小對不上）：不寫入任何東西。" % p)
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
        problems.append("還沒有建置：先 `weave device build %s`" % key)
    else:
        meta = json.loads(bi.read_text())
        extra.update(image_values=meta["values"], app_sha256=meta["app_sha256"])
        if meta["values"] != "real":
            problems.append("最近一次建置用的是 --test-values 的假值（Wi-Fi 與金鑰是假的），不能燒；用真的 secrets 檔重新 `weave device build %s`" % key)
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
        ("確認身分（唯讀；MAC 前綴要是 %s）" % info["mac_prefix"], esptool(info, port, "chip_id")),
        ("確認 flash 大小（唯讀；要是 %s＝%d bytes，板子拿錯就停）" % (size, info["flash_bytes"]),
         esptool(info, port, "flash_id")),
        ("寫入 bootloader（0x0）、分區表（0x8000）、otadata（0x10000）、app（factory，0x20000）；esptool 寫完會用 MD5 驗證；不碰 nvs（0x9000）",
         esptool(info, port, "write_flash", "@flash_args")),
        ("再驗一次：flash 內容和映像逐位元組比對", esptool(info, port, "verify_flash", *verify)),
        (reboot_title(info, "重開機進新韌體"),
         esptool(info, port, "chip_id", after=reset_after(info))),
    ]
    return steps, extra, problems


def rescue_flash_plan(key, port, backup):
    """flash_plan(rescue=True)：factory ← 救援映像、清 otadata、驗證、重開機（最後一步 reset_after）。"""
    info = BOARDS[key]
    if not info.get("rescue"):
        raise DeviceError("板子 %s 沒有救援映像" % key)
    problems, extra = [], {}
    try:
        bd = build_dir(key, rescue=True)
    except DeviceError as e:
        problems.append(str(e))
        bd = Path("/nonexistent")
    bi = bd / "build-info.json"
    app = next(iter(sorted(bd.glob("edgeweave_*.bin"))), None)
    if not bi.exists() or app is None:
        problems.append("還沒有建置救援映像：先 `weave device build %s --rescue`（要用真的 secrets 檔，救援映像也要連 Wi-Fi 與 Hub）" % key)
    else:
        meta = json.loads(bi.read_text())
        extra.update(image_values=meta["values"], app_sha256=meta["app_sha256"], image_role=meta.get("role"))
        if meta.get("role") != "rescue":
            problems.append("%s 不是救援映像（build-info.json 的 role 不是 rescue）" % bd)
        if meta["values"] != "real":
            problems.append("救援映像是 --test-values 的假值建置（Wi-Fi 與金鑰是假的），不能燒；用真的 secrets 檔重新 `weave device build %s --rescue`" % key)
        if meta.get("app_sha256") != sha256_file(app):
            problems.append("救援映像檔和 build-info.json 的 sha256 對不上（建置之後被動過）")
        if app.stat().st_size > RESCUE_MAX_BYTES:
            problems.append("救援映像 %d bytes 放不進 factory（上限 %d bytes）" % (app.stat().st_size, RESCUE_MAX_BYTES))
    try:
        extra["backup_sha256"] = verify_backup_manifest(backup)["sha256"]
    except DeviceError as e:
        problems.append(str(e))
    img = str(app) if app else "<救援映像>"
    size = "0x%x" % info["flash_bytes"]
    factory, otadata = "0x%x" % FACTORY_OFFSET, ("0x%x" % OTADATA_OFFSET, "0x%x" % OTADATA_SIZE)
    steps = [
        ("確認身分（唯讀；MAC 前綴要是 %s）" % info["mac_prefix"], esptool(info, port, "chip_id")),
        ("確認 flash 大小（唯讀；要是 %s＝%d bytes，板子拿錯就停）" % (size, info["flash_bytes"]),
         esptool(info, port, "flash_id")),
        ("把救援映像寫進 factory（%s）；esptool 寫完會用 MD5 驗證；不碰 bootloader、分區表、nvs、OTA 槽" % factory,
         esptool(info, port, "write_flash", "--flash_mode", "keep", "--flash_size", "keep", factory, img)),
        ("清掉 otadata（%s 起 %s bytes）：bootloader 在 otadata 空白時開 factory，這樣第一次開機就是救援映像；之後 Hub 推的版本寫進 OTA 槽" % (otadata[0], otadata[1]),
         esptool(info, port, "erase_region", *otadata)),
        ("再驗一次：factory 內容和救援映像逐位元組比對", esptool(info, port, "verify_flash", factory, img)),
        (reboot_title(info, "重開機進救援映像（畫面應該是「救援模式」）"),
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
        ("確認身分（唯讀；MAC 前綴要是 %s）" % info["mac_prefix"], esptool(info, port, "chip_id")),
        ("確認 flash 大小（唯讀；要是 %s＝%d bytes，板子拿錯就停）" % (size, info["flash_bytes"]),
         esptool(info, port, "flash_id")),
        ("把整份備份寫回 0x0（還原成備份當時的產品韌體；會覆蓋 nvs 與其他分區，回到備份當時的狀態）",
         esptool(info, port, "write_flash", "--flash_mode", "keep", "--flash_size", "keep", "0x0", str(backup))),
        ("驗證：flash 內容和備份比對", esptool(info, port, "verify_flash", "0x0", str(backup))),
        (reboot_title(info, "重開機"),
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


def finish_backup(a_path, b_path, flash_bytes, port_info=None):
    """比對兩份備份、寫 manifest。回傳 manifest；不合就丟 DeviceError。"""
    a, b = Path(a_path), Path(b_path)
    if a.stat().st_size != flash_bytes or b.stat().st_size != flash_bytes:
        raise DeviceError("備份大小不對（要 %d bytes）" % flash_bytes)
    ha, hb = sha256_file(a), sha256_file(b)
    if ha != hb:
        raise DeviceError("兩次讀出來的內容不同（%s… ≠ %s…）：備份不可信，不寫入任何東西" % (ha[:12], hb[:12]))
    data = a.read_bytes()[0x8000:0x8002]
    if data != b"\xaa\x50":
        raise DeviceError("0x8000 沒有分區表魔數：這可能不是正確的板子或讀取不完整")
    b.unlink()
    meta = {"verified": True, "sha256": ha, "size": flash_bytes, "taken_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "read_twice_identical": True}
    a.with_suffix(".json").write_text(json.dumps(meta, indent=1))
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
    raise DeviceError("找不到在跑的 Hub 連線檔（試過 %s）" % "、".join(x for x in cands if x))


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
            raise DeviceError("送出喚醒後 %.0f 秒內，Hub 的能力池沒有出現 %s" % (timeout_s, name))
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
            raise DeviceError("等了 %.0f 秒沒有看到板子的序列埠：它可能還在深睡（要先等它計時醒來一次，"
                              "醒來後看到 USB 就會進有線待命，之後喚醒只要幾秒）" % wait_s)
        time.sleep(1.0)
    say("序列埠 %s，送出喚醒…" % port)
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
        raise DeviceError("找不到 %s 的 project() 名稱" % key)
    return m.group(1)


def _guard_build_of(src, bi, drill):
    """映像的建置資訊（build-info.json）說它不是一般版本時的拒絕條件：救援映像永遠不公告成 OTA 更新；帶 --sdk-opt 的試驗建置只准 --drill。"""
    if bi.get("role") == "rescue":
        raise DeviceError("%s 是救援映像（role: rescue），只能用 `weave device flash <板子> --rescue` 燒進 factory，不能公告成 OTA 更新" % src)
    if bi.get("sdk_opts") and not drill:
        raise DeviceError("最近一次建置帶了 --sdk-opt（%s，試驗用的程式），不能公告給真機 OTA；演練用的映像加 --drill（版號 drill-…）" % "、".join(bi["sdk_opts"]))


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
            raise DeviceError("還沒有建置：先 `weave device build %s`" % key)
        bi = json.loads(bi_path.read_text())
        if bi.get("values") != "real":
            raise DeviceError("最近一次建置是假值（test），不能公告給真機 OTA")
        _guard_build_of("最近一次建置", bi, drill)
        if image is None:
            apps = sorted(build_dir(key).glob("edgeweave_*.bin"))
            if not apps:
                raise DeviceError("建置目錄裡找不到 app 映像")
            image = str(apps[0])
    src = Path(image)
    if not src.exists():
        raise DeviceError("映像不存在：%s" % src)
    data = src.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if bi and bi.get("app_sha256") not in (None, sha):
        bi = {}                      # 明確給的映像不是最近一次建置的
        if version is None:
            raise DeviceError("%s 不是最近一次建置的映像，不知道它的版本：用 --version 指定" % src)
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
        raise DeviceError("不知道版本：用 --version 或先建置")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", version):
        raise DeviceError("韌體版本只能是 1–40 個英數字、. _ -")
    if drill and not DRILL_VERSION.fullmatch(version):
        raise DeviceError("--drill 的版號必須以 drill- 開頭（例如 drill-bad-1）：演練映像不能占用正式版號")
    if not drill and version.startswith("drill-"):
        raise DeviceError("版號 drill-… 是演練專用，要加 --drill 才能公告")
    if not drill:
        rebuild = "bin/weave device build %s --fw-version <X>" % key
        if own and own != version:
            raise DeviceError("--version %s 和映像自己的版號 %s 不一樣：公告的版號必須等於燒進映像的版號，否則裝置重開機後回報的是 %s，Hub 之後不會再推更新給它。"
                              "請用 `%s` 重新建置，再公告" % (version, own, own, rebuild))
        if not is_release_version(version):
            raise DeviceError("版號 %s 不是正式版號（要像 v0.2.8 的數字版號）：跑這個版號的裝置之後無法再用 OTA 更新（Hub 比不出新舊、不會推）。"
                              "請用 `%s` 重新建置，再公告" % (version, rebuild))
    if Path(str(src) + ".drill.json").exists() and not drill:
        raise DeviceError("%s 是 tools/ota_drill.py 做的演練映像：要加 --drill（版號 drill-…）才能公告，不能當正式版推出去" % src)
    try:
        got, built = app_image_info(data)
    except MoltReleaseError as e:
        raise DeviceError("%s：%s" % (src, e)) from None
    want = project_name_for(key)
    if got != want and not drill:
        raise DeviceError("映像是專案「%s」，板子 %s 要的是「%s」：不公告" % (got, key, want))
    meta = write_latest(sd / "firmware", version, data, info["board"], drill=drill)
    meta["project"] = got
    found = Path(elf) if elf else next((c for c in crashdecode.elf_candidates(src, got) if c.is_file()), None)
    meta["symbols"] = crashdecode.store_elf(sd / "firmware", data, found, info["board"], version)
    return meta


def symbols_text(sym):
    """公告後一行：符號檔（ELF）存了沒有。沒存的原因是警告，不是失敗（公告照常）。"""
    from hub import crashdecode
    if not sym:
        return "沒有保存符號檔"
    if sym["state"] in ("stored", "exists"):
        return "符號檔已保存：symbols/%s.elf（%.1f MB，%s；每種板子只留最近 %d 份，更舊的在公告新版時清掉）" % (
            sym["sha256"], sym["size"] / 1048576.0, "已有同一份" if sym["state"] == "exists" else "新存", crashdecode.SYMBOLS_KEEP)
    return "注意：沒有保存符號檔。%s" % sym["reason"]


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
OTA_VERDICT_TEXT = {
    "up_to_date": "已經是公告版",
    "update_pending": "公告版比較新，還沒推（Hub 運行中時幾秒內會推給已連線的節點；沒連線的等它下次連上）",
    "differs": "版本和公告不同，但 Hub 不會推（裝置比較新、或是開發版、版號解析不出來）",
    "downloading": "正在下載",
    "rebooting": "已推完，等它重開機換版",
    "waiting_battery": "裝置電量不夠（要高於 30% 或插電），晚點再推",
    "waiting_user": "裝置的更新方式是「先問我」，等使用者在裝置上按「現在更新」",
    "cancelled": "使用者在裝置上取消了這個版本，不再自動推（等他再按「現在更新」）",
    "rejected": "{version} 被裝置退回（開機失敗），不會再自動推（公告換成別的版本才會再推；使用者在裝置上按「現在更新」可以手動再試）",
    "failed": "上次推送失敗",
    "skipped": "沒有推送",
    "unknown": "沒有足夠資料判斷",
}


def ota_verdict_text(n):
    """verdict 的白話（有些要帶公告的版號）。"""
    return OTA_VERDICT_TEXT[n["verdict"]].format(version=n.get("published") or "公告版")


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
            notes.append("節點重開機了：從緩衝裡最舊的一行重讀（上一次開機的尾巴還在；新的一次從 === boot #N … === 那行開始）")
        if reply.get("dropped"):
            notes.append("漏了 %d 行：讀得比節點寫得慢，被環形緩衝擠掉了" % reply["dropped"])
        out = [l["text"] for l in reply.get("lines", [])]
        self.after = reply["next"]
        self.epoch = reply["epoch"]
        self.seen = True
        return out, notes, bool(reply.get("more"))


def _log_cap(node):
    caps = [x for x in node.get("caps", []) if x["kind"] == "sys.log"]
    if not caps:
        raise DeviceError("節點 %s 沒有 sys.log 能力（韌體太舊：先把這版韌體用 USB 燒上去一次，之後才能遠端讀 log）" % node["name"])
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
            self.note("hold 沒成功（%s）；節點可能已經睡了" % e)
            return False
        if isinstance(r, dict) and r.get("ok") is False:
            self.note("節點拒絕 hold：%s" % r.get("error"))
            return False
        self.boot_id = node.get("boot_id")
        self.at = time.monotonic()
        self.held = True
        if fresh:
            self.note("節點 %s 出現了，已 hold %d 秒（讀完或結束時放開）" % (node["name"], self.hold_s))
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
            raise DeviceError("等了 %g 秒，節點 %s 都沒出現在能力池（深睡中？沒接 USB 資料線的節點要等它下一次醒來；"
                              "有線待命的節點可以用 `weave device wake` 叫它）" % (wait_s, node_ref))
        if not announced:
            note("節點 %s 現在不在能力池，最多等 %g 秒，出現就先 hold 再讀" % (node_ref, wait_s))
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
                    raise RpcError("offline: 能力池裡沒有節點 %s" % node_ref)
                if holder is not None:
                    await holder.ensure(node)       # 先留住再讀：節點收到答覆後只多等 1 秒就睡
                reply = await c.rpc(node["node_id"], _log_cap(node), "tail", cur.args(), timeout=15.0)
            except RpcError as e:
                transient = str(e).startswith(("offline", "timeout"))
                if transient and holder is not None and not follow and time.monotonic() < deadline:
                    await asyncio.sleep(0.1)        # 一次性讀取：在 --wait 的時限內，節點剛好睡走就等下一次
                    continue
                if not transient or not follow:
                    raise DeviceError("讀不到 %s 的 log：%s（節點深睡時讀不到，醒著才行；插 USB 時用 `weave device wake` 叫它，或加 `--wait 秒` 等它下一次醒來）" % (node_ref, e)) from None
                if not waiting:
                    note("節點 %s 現在離線（深睡中？），醒來我就接著讀" % node_ref)
                    waiting = True
                await asyncio.sleep(interval if holder is None else min(interval, 0.2))
                continue
            if waiting:
                note("節點回來了")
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


async def call_firmware(hub_file, node_ref, method, wait_s=0, hold_s=HOLD_SECONDS):
    """經 Hub 呼叫節點的 sys.firmware 方法（status、rescue…，都不帶參數）；回覆多帶 node、node_id、boot_id。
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
            raise DeviceError("能力池裡沒有節點 %s（深睡中？加 `--wait 秒` 等它下一次醒來）" % node_ref)
        caps = [x for x in node.get("caps", []) if x["kind"] == "sys.firmware"]
        if not caps:
            raise DeviceError("節點 %s 沒有 sys.firmware 能力（韌體太舊）" % node_ref)
        if holder is not None:
            await holder.ensure(node)
        try:
            r = await c.rpc(node["node_id"], caps[0]["id"], method, {}, timeout=15.0)
        except RpcError as e:
            raise DeviceError("節點 %s 的韌體方法 %s 失敗：%s" % (node_ref, method, e)) from None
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
            raise DeviceError("能力池裡沒有節點 %s（深睡中？加 `--wait 秒` 等它下一次醒來）" % node_ref)
        caps = [x for x in node.get("caps", []) if x["kind"] == "sys.debug"]
        if not caps:
            raise DeviceError("節點 %s 沒有 sys.debug 能力（韌體太舊或這塊板子沒有除錯模式）" % node_ref)
        if holder is not None:
            await holder.ensure(node)
        try:
            r = await c.rpc(node["node_id"], caps[0]["id"], method, args, timeout=15.0)
        except RpcError as e:
            raise DeviceError("節點 %s 的除錯方法 %s 失敗：%s" % (node_ref, method, e)) from None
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
        head = "除錯中（接電源，不限時）" if r.get("on_power") else "除錯中，剩 %d 分鐘（電池）" % (r.get("budget_left_min") or 0)
    else:
        head = "除錯模式關閉中（現在判定：%s）" % ("接電源" if r.get("on_power") else "用電池")
    lines = ["%s：%s" % (r.get("node"), head)]
    if r.get("by"):
        lines.append("  誰打開的：%s（%s）" % (r["by"], r.get("from") or "?"))
    return "\n".join(lines)


async def read_firmware_identity(hub_file, node_ref, wait_s=0, hold_s=HOLD_SECONDS):
    """經 Hub 呼叫節點的 sys.firmware.status：目前在哪個槽、發行版號、映像自己的版本字串、有沒有待確認、有沒有被回滾過。"""
    return await call_firmware(hub_file, node_ref, "status", wait_s, hold_s)


async def request_rescue(hub_file, node_ref, wait_s=0, hold_s=HOLD_SECONDS):
    """經 Hub 對節點呼叫 sys.firmware.rescue：節點先回覆，再把開機分區指到 factory（救援映像）並重開機。
    回覆 ok=false 就是節點拒絕（沒有 factory 映像），不重開機。"""
    r = await call_firmware(hub_file, node_ref, "rescue", wait_s, hold_s)
    if not r.get("ok"):
        raise DeviceError("節點 %s 拒絕救援：%s" % (node_ref, r.get("error", "沒有說明")))
    return r


def format_firmware_identity(r):
    """一眼看出 OTA 有沒有生效：slot 是不是換了、version 是不是新的、有沒有被回滾。"""
    lines = ["節點 %s（boot_id %s）" % (r["node"], r.get("boot_id")),
             "  執行中的槽：%s" % r.get("slot"),
             "  發行版號 version：%s" % r.get("version"),
             "  映像自己的版本 image：%s" % r.get("image", "（舊韌體沒有回報）"),
             "  待確認 pending：%s（是＝新版還沒連上 Hub 確認，重開機前沒確認就回滾）" % ("是" if r.get("pending") else "否")]
    if "rejected" in r:
        lines.append("  回滾過 rejected：%s（是＝有一個槽被 bootloader 判定過壞，更新曾被退回）" % ("是" if r["rejected"] else "否"))
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI

def add_parser(sub):
    from cli.lang import T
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
                   help="印 Hub 存好的除錯 log（flash 那段）：不給 KEY 印最新一段，給 KEY（debug.jsonl 裡的 key）印那一段")
    q.add_argument("--state-dir", default=None, help=T("cli.device.h22"))
    q = mk("debug", T("cli.device.h_debug"))
    q.add_argument("node", help=T("cli.device.h26"))
    q.add_argument("action", choices=["on", "off", "status"], help=T("cli.device.h_debug_action"))
    q.add_argument("--minutes", type=int, default=None, metavar="N", help=T("cli.device.h_debug_minutes"))
    q.add_argument("--wait", type=float, default=0, metavar=T("cli.device.h31"), help=T("cli.device.h32"))
    q.add_argument("--hub-file", default=None, help=T("cli.device.h12"))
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
    from cli.report import Report, die
    rep = Report("device-" + a.dev_cmd, getattr(a, "json", False))
    try:
        if a.dev_cmd == "wake":
            r = wake(a.board, a.port, a.wait, a.hold, a.hub_file, rep.say)
            rep.data.update(r)
            rep.say("節點 %s 已醒來上線：node_id 0x%016x，boot_id %s" % (r["node"], r["node_id"], r["boot_id"]))
            return rep.finish()
        if a.dev_cmd == "log" and getattr(a, "session", None) is not None:
            from hub import debuglog
            state_dir = state_dir_for(getattr(a, "state_dir", None))
            rows = debuglog.read_sessions(state_dir, a.node)
            if not rows:
                raise DeviceError("節點 %s 沒有存好的除錯 log（Debug Mode 要開著過一次開機、Hub 收存完才有；目錄：%s）" % (a.node, state_dir))
            want = a.session
            row = rows[-1] if want == "latest" else next((r for r in rows if r["key"] == want), None)
            if row is None:
                raise DeviceError("沒有這段除錯 log：%s（有：%s）" % (want, "、".join(r["key"] for r in rows)))
            lines = debuglog.read_log(state_dir, a.node, row["key"])
            if lines is None:
                raise DeviceError("這段除錯 log 的檔案不在了：%s" % row["key"])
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
                note("%d 行" % n)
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
                        raise DeviceError("節點 %s 拒絕打開除錯模式：%s" % (a.node, r.get("error", "沒有說明")))
                    rep.data.update(r)
                    rep.say("節點 %s 的除錯模式已打開（電池額度 %d 分鐘，接電源不限時）：%s" % (r["node"], r.get("budget_left_min") or 0, who))
                elif a.action == "off":
                    r = asyncio.run(call_debug(hub_file_for(a.hub_file), a.node, "disable", {"by": who, "from": "cli"}, wait_s=a.wait))
                    if not r.get("ok"):
                        raise DeviceError("節點 %s 拒絕關閉除錯模式：%s" % (a.node, r.get("error", "沒有說明")))
                    rep.data.update(r)
                    rep.say("節點 %s 的除錯模式已關閉（%s 關的）" % (r["node"], who))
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
            rep.say("節點 %s 收到救援指令：它會回到 factory 救援映像（畫面「救援模式」）。" % r["node"])
            rep.say("下一步：`weave device fw %s --wait 120` 看 slot 是不是 factory；公告過比 v0.0.0 新的版本時 Hub 會自動把它推回 OTA 槽。" % r["node"])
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
                    rep.say("這是演練公告（drill）：Hub 對每個節點同一個演練版號只推一次（結果不管是拒收、失敗或開機失敗被退回都不再推）；演練完用正式版號重新公告，或刪掉 latest-%s.json" % r["board"])
                rep.say("已公告韌體 %s 給 %s（%d bytes，sha256 %s…）：Hub 運行中幾秒內會推給已連線的同板子節點；睡著的節點下次醒來（連上 Hub 宣告後）自動檢查" % (
                    r["version"], r["board"], r["size"], r["sha256"][:16]))
                rep.say(symbols_text(r.get("symbols")))
            else:
                r = ota_status(a.state_dir)
                rep.data.update(r)
                for l in r["latest"]:
                    rep.say("公告版（%s）：%s（%d bytes）" % (l.get("board"), l["version"], l["size"]))
                if not r["latest"]:
                    rep.say("還沒有公告任何韌體版")
                if r["legacy_unscoped"]:
                    rep.say("注意：還有舊版 latest.json（沒有 board 欄位），Hub 不會推它；用 `weave device ota publish --board …` 重新公告")
                for n in r["nodes"]:
                    rep.say("  %s：跑 %s，公告 %s → %s%s" % (n.get("node"), n.get("running") or "?", n.get("published") or "（無）",
                                                         ota_verdict_text(n),
                                                         "（%s/%s）" % (n.get("received"), n.get("total")) if n["verdict"] in OTA_IN_PROGRESS else ""))
                    if n.get("error") and n["verdict"] in ("failed", "skipped", "waiting_battery", "waiting_user"):
                        rep.say("    %s" % n["error"])
                    if n.get("evidence"):
                        rep.say("    %s" % n["evidence"]["sentence"])
                        if n["evidence"]["keys"]:
                            rep.say("    證據：%s（`weave device health %s` 看完整當機紀錄與解碼）" % ("、".join(n["evidence"]["keys"]), n.get("node")))
                        if n["evidence"].get("trial_keys"):
                            rep.say("    試開機的 log：%s（存在 Hub 的狀態目錄 nodes/%s/trials/）" % ("、".join(n["evidence"]["trial_keys"]), n.get("node")))
            return rep.finish()
        if a.dev_cmd == "build":
            r = build(a.board, a.test_values, a.env, fw_version=a.fw_version, sdk_opts=a.sdk_opt, rescue=a.rescue)
            rep.data.update(r)
            if r["ok"]:
                rep.say("建置成功（%s%s，值＝%s）" % (r["board"], " 救援映像" if a.rescue else "", r["values"]))
                rep.say("app %d bytes；%d bytes 的 app 槽還剩 %d bytes（%d%%）" % (r["app_bytes"], r["slot_bytes"], r["free_bytes"], r["free_percent"]))
                rep.say("映像：%s（含 Wi-Fi 與金鑰，視為機密，不要外傳）" % r["build_dir"])
                if r["values"] == "test":
                    rep.say("這是假值建置：只證明編得過，不能燒。")
            else:
                rep.fail("建置失敗（結束碼非 0）。完整輸出：%s" % r["log"])
                for e in r.get("errors", []):
                    rep.say("  " + e)
            return rep.finish()
        if a.dev_cmd == "doctor":
            label = {"ok": "[好]", "warn": "[注意]", "missing": "[缺]"}
            items = doctor_checks()
            for name, st, text, fix in items:
                rep.say("%s %s：%s%s" % (label[st], name, text, ("  → " + fix) if st != "ok" and fix else ""))
                if st == "missing":
                    rep.ok = False
            rep.data["checks"] = [{"name": n, "status": s, "detail": t, "fix": f} for n, s, t, f in items]
            return rep.finish()
        if a.dev_cmd == "ports":
            ports = list_ports()
            rep.data["ports"] = ports
            rep.say("%d 個序列埠" % len(ports) if ports else "沒有看到序列埠（沒有接板子）")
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
        rep.say(("執行" if a.execute else "計畫（沒有執行；加 --execute 才會做）") + "：%s %s" % (a.dev_cmd, key))
        for i, (title, cmd) in enumerate(steps, 1):
            rep.say("%d. %s" % (i, title))
            if cmd:
                rep.say("   $ " + " ".join(shlex.quote(c) for c in cmd))
        rep.data["steps"] = [{"title": t, "command": c} for t, c in steps]
        rep.data["executed"] = False
        rep.data["blocked_by"] = problems
        for pr in problems:
            rep.say("現在不能執行：" + pr)
        if not a.execute:
            return rep.finish()
        if problems:
            rep.fail("--execute 被拒絕（上面列的條件沒有滿足），沒有做任何事。")
            return rep.finish()
        # 條件都滿足才等板子：先等醒來出現序列埠並自動進下載模式（全程免按鍵；已經在下載模式就直接用），
        # 再用真正的序列埠重建一次步驟才執行（顯示的計畫不變，只是 port 換成真的）。
        port = wait_and_enter_download(info, a.port, info["mac_prefix"], getattr(a, "wait", 1800),
                                       rep.log_path.with_suffix(".sync.log"), rep.say)
        rep.data["port"] = port
        steps, extra, problems, first = plan_with(port)
        rep.data.update(extra)
        if problems:
            rep.fail("--execute 被拒絕（重建步驟時條件變了），沒有做任何事。")
            return rep.finish()
        Path(getattr(a, "out", ROOT / "out" / "backups")).mkdir(parents=True, exist_ok=True)
        cwd = build_dir(key, rescue=getattr(a, "rescue", False)) if a.dev_cmd == "flash" else ROOT
        res = run_steps(steps, cwd, rep.log_path.with_suffix(".esptool.log"), info["mac_prefix"], info["flash_bytes"])
        rep.data["executed"] = True
        rep.data["results"] = [{"step": t, "result": r} for t, r in res]
        if any(r not in (0, "manual") for _, r in res):
            rep.fail("有一步失敗了，後面的沒有做。完整輸出：%s" % rep.log_path.with_suffix(".esptool.log"))
        elif a.dev_cmd == "backup":
            first = Path(first)
            meta = finish_backup(first, first.with_name(first.name.replace("-a.bin", "-b.bin")), info["flash_bytes"])
            rep.say("備份驗證通過：%s sha256 %s…" % (first, meta["sha256"][:16]))
            rep.data.update(backup=str(first), **meta)
        return rep.finish()
    except DeviceError as e:
        return die(str(e), rep.as_json, 1)
