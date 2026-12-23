"""當機證據的解碼：公告時保存「那一版的 ELF」，Hub 存當機紀錄時用它把 pc 與回溯位址解成「函式 檔案:行號」。

一個狀態一個主人：
  - ELF 在 `<狀態目錄>/firmware/symbols/<ELF 的 sha256>.elf`（`weave device ota publish` 公告時存；檔名就是身分，同一個建置只有一份），旁邊 `<sha256>.json` 記是哪個板子、哪一版、什麼時候存的。
    映像（.bin）的 ESP app desc 裡有它的 ELF 的 sha256（`app_elf_sha256`，映像位移 176，共 32 位元組）；裝置當機摘要的 `app=` 是同一個 sha256 的前 8 個十六進位字元。
    所以「ELF 是不是這個映像的建置產物」「這份當機屬於哪個 ELF」都是比 sha256，不靠檔名、版號或建置目錄裡「最新的那個」。
  - 解碼結果在 resets.jsonl 同一筆紀錄的 `decoded`（hub/nodehealth.py 存），不另開檔。
  - 白話結論（一句話）在 cli/health.py：它擁有措辭，這裡只回資料。
保留策略：映像（.bin）沒有清理策略（每版一個檔、不動）；ELF 大很多（metalio 約 17 MB，映像約 2.4 MB），所以每種板子只留最近 SYMBOLS_KEEP 個，公告新版時順便清掉更舊的。
當機通常在公告後不久發生、Hub 當下就解碼並寫進紀錄，之後不再需要 ELF，所以只留最近幾版就夠。
找不到 ELF 或解碼工具、sha256 對不上、工具跑失敗，都回「為什麼沒解」（decoded.state／reason），留下原始位址，不丟例外：證據不能因為解碼壞了而不見。
序列埠上的 IDF 當機文字（parse_idf_panic／decode_idf_panic）先收成同一種摘要，再走 decode_panic：不另查 ELF、不另比 sha、不另跑 addr2line。
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from hub import msg

APP_SHA_OFFSET = 176           # esp_app_desc_t.app_elf_sha256 在映像裡的位置：app desc 在 32，欄位在 desc 的 144
APP_SHA_LEN = 32
SYMBOLS = "symbols"
SYMBOLS_KEEP = 5               # 每種板子留最近幾份 ELF
MIN_PREFIX = 8                 # 裝置回報的 app sha 前綴至少這麼長才拿來找（太短會認錯）
TOOL = "xtensa-esp32s3-elf-addr2line"
TOOL_TIMEOUT_S = 30.0
MAX_ADDRS = 24

# decoded.state
OK, NO_APP, NO_ELF, NO_TOOL, MISMATCH, FAILED, NO_ADDR = "ok", "no_app", "no_elf", "no_tool", "sha_mismatch", "failed", "no_addr"

# The stored `reason` of the state "failed", the only one the state does not say in full: cli/health.py recognizes these formats to say them in the reader's language.
FAILED_WHY = "解碼失敗：%s"
TOOL_EXIT = "addr2line 結束碼 %d：%s"
NO_FRAMES = "addr2line 一個位址都解不出來（ELF 的符號不含這些位址？）"


def symbols_dir(firmware_dir):
    return Path(firmware_dir) / SYMBOLS


def app_elf_sha(image):
    """映像的 ELF sha256（十六進位，64 字元）。映像太短、或這一欄全是 0（不是 IDF 建出來的）回 None。"""
    if len(image) < APP_SHA_OFFSET + APP_SHA_LEN:
        return None
    raw = bytes(image[APP_SHA_OFFSET:APP_SHA_OFFSET + APP_SHA_LEN])
    return raw.hex() if any(raw) else None


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def elf_candidates(image_path, project=None):
    """公告時，同一次建置的 ELF 可能在哪：映像旁邊同名的 .elf，或專案名的 .elf（IDF 的建置目錄：<project>.bin 與 <project>.elf 在一起）。"""
    image_path = Path(image_path)
    out = [image_path.with_suffix(".elf")]
    if project:
        out.append(image_path.parent / (project + ".elf"))
    return [p for i, p in enumerate(out) if p not in out[:i]]


def store_elf(firmware_dir, image, elf_path, board, version, keep=SYMBOLS_KEEP, clock=time.time):
    """把這個映像的 ELF 存進 symbols/。回 {"state": "stored"|"exists"|"missing"|"mismatch"|"unchecked", "reason", "sha256", "size", "file"}；從不丟例外（找不到 ELF 只是警告，不擋公告）。
    只有 sha256 對得上映像裡記的 ELF sha256 才存：不存「看起來像」的檔案（建置目錄裡的 ELF 會被下一次建置蓋掉，存錯版本比沒有更糟）。"""
    want = app_elf_sha(image)
    if want is None:
        return {"state": "unchecked", "reason": msg.M("crash.elf_unchecked"), "sha256": None}
    if elf_path is None or not Path(elf_path).is_file():
        return {"state": "missing", "reason": msg.M("crash.elf_none") if elf_path is None else msg.M("crash.elf_missing", path=elf_path), "sha256": want}
    try:
        got = file_sha256(elf_path)
    except OSError as e:
        return {"state": "missing", "reason": msg.M("crash.elf_unreadable", err=e), "sha256": want}
    if got != want:
        return {"state": "mismatch", "reason": msg.M("crash.elf_other", path=elf_path, got=got[:12], want=want[:12]), "sha256": want}
    d = symbols_dir(firmware_dir)
    d.mkdir(parents=True, exist_ok=True)
    dst = d / (want + ".elf")
    state = "exists" if dst.is_file() and dst.stat().st_size == Path(elf_path).stat().st_size else "stored"
    if state == "stored":
        tmp = d / (want + ".elf.tmp")
        shutil.copyfile(elf_path, tmp)
        os.replace(tmp, dst)
    meta = {"sha256": want, "board": board, "version": version, "size": dst.stat().st_size, "stored_at": clock()}
    (d / (want + ".json")).write_text(json.dumps(meta, indent=1))
    pruned = prune(firmware_dir, board, keep)
    return {"state": state, "sha256": want, "size": meta["size"], "file": str(dst), "pruned": pruned}


def prune(firmware_dir, board, keep=SYMBOLS_KEEP):
    """這種板子的 ELF 只留最近 keep 份（依存進來的時間），更舊的連同它的 json 刪掉；回被刪的 sha256。別的板子不動。"""
    d = symbols_dir(firmware_dir)
    metas = []
    for p in d.glob("*.json"):
        try:
            m = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(m, dict) and m.get("board") == board and isinstance(m.get("stored_at"), (int, float)):
            metas.append(m)
    metas.sort(key=lambda m: m["stored_at"], reverse=True)
    gone = []
    for m in metas[keep:]:
        for suffix in (".elf", ".json"):
            try:
                (d / (m["sha256"] + suffix)).unlink()
            except OSError:
                pass
        gone.append(m["sha256"])
    return gone


def find_elf(firmware_dir, app_prefix):
    """app sha 前綴 → 存好的 ELF 路徑；沒有（前綴太短、沒存過、被清掉）回 None。前綴對到不只一份（不可能，除非前綴被截得太短）也回 None。"""
    if not isinstance(app_prefix, str) or len(app_prefix) < MIN_PREFIX or not re.fullmatch(r"[0-9a-f]+", app_prefix):
        return None
    hits = sorted(symbols_dir(firmware_dir).glob(app_prefix + "*.elf"))
    return hits[0] if len(hits) == 1 else None


def tools_root(env=None):
    """The folder Espressif's installer puts its tools into: $IDF_TOOLS_PATH, else ~/.espressif."""
    env = os.environ if env is None else env
    return Path(env["IDF_TOOLS_PATH"]).expanduser() if env.get("IDF_TOOLS_PATH") else Path.home() / ".espressif"


def find_addr2line(configured=None, env=None):
    """解碼用的 addr2line：設定（edgeweave.toml 的 addr2line、EDGEWEAVE_ADDR2LINE）> PATH > ESP-IDF 的工具資料夾（$IDF_TOOLS_PATH 或 ~/.espressif）裡最新的。找不到回 None。
    設定了但檔案不能用就回 None（不默默改用別的：設定錯了要看得出來）。"""
    env = os.environ if env is None else env
    if configured is None:
        try:
            from plugins.loader import addr2line_setting
            configured = addr2line_setting()
        except Exception:  # noqa: BLE001 設定檔壞了不能讓解碼崩掉：當作沒設定
            configured = None
    if configured:
        p = Path(configured).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    on_path = shutil.which(TOOL, path=env.get("PATH"))
    if on_path:
        return on_path
    found = sorted((tools_root(env) / "tools" / "xtensa-esp-elf").glob("*/xtensa-esp-elf/bin/" + TOOL))
    return str(found[-1]) if found else None


# ---------------------------------------------------------------- 當機摘要（節點回報的文字行）

HEX = re.compile(r"0x[0-9a-fA-F]{1,8}")


def parse_panic(lines):
    """節點的當機摘要行（ew_panic_format 的格式；遠端 log 的舊辦法行前面多一段時間與 tag，不影響）→
    {"task", "cause", "cause_name", "pc", "vaddr", "reset", "app", "bt": [位址…], "corrupted"}。讀不懂的欄位是 None／空。"""
    out = {"task": None, "cause": None, "cause_name": None, "pc": None, "vaddr": None, "reset": None, "app": None, "bt": [], "corrupted": False}
    for line in lines or ():
        line = str(line)
        if "task=" in line:
            head = line[line.index("task="):]
            m = re.match(r"task=(\S+) cause=(\d+)(?: (\S+))?", head)
            if m:
                out["task"], out["cause"], out["cause_name"] = m.group(1), int(m.group(2)), m.group(3)
            for key in ("pc", "vaddr"):
                m = re.search(r"\b%s=(0x[0-9a-fA-F]+)" % key, head)
                if m:
                    out[key] = m.group(1).lower()
            for key in ("reset", "app"):
                m = re.search(r"\b%s=(\S+)" % key, head)
                if m:
                    out[key] = m.group(1)
        else:
            m = re.search(r"(?:^|\s)bt\s+(?=0x|\(none\))(.*)$", line)
            if m:
                out["bt"] += [a.lower() for a in HEX.findall(m.group(1))]
                out["corrupted"] = out["corrupted"] or "(corrupted)" in m.group(1)
    return out


def addresses(parsed):
    """要解的位址：pc 在最前面，回溯接在後面，去掉重複（回溯第一個通常就是 pc）、最多 MAX_ADDRS 個。"""
    seq = ([parsed["pc"]] if parsed["pc"] else []) + parsed["bt"]
    return ["0x%08x" % a for a in dict.fromkeys(int(a, 16) for a in seq) if a][:MAX_ADDRS]


def _split_location(text):
    """addr2line 的 `file:line`（可能帶 ` (discriminator N)`）→ (檔, 行號或 None)。"""
    text = re.sub(r"\s*\(discriminator \d+\)\s*$", "", text.strip())
    path, sep, ln = text.rpartition(":")
    if not sep:
        return text, None
    return path, int(ln) if ln.isdigit() else None


def run_addr2line(tool, elf, addrs, timeout=TOOL_TIMEOUT_S, runner=None):
    """addr2line -a -f -i -C -e ELF 位址…：每個位址一組輸出（`0x…` 一行，之後每個函式「函式名」「檔:行」兩行；-i 把內聯展開，最內層在前）。
    回 {位址: [{"func", "file", "line", "inlined"}]}；解不出來的（`??`）不出現。runner 給測試／別的執行方式（預設 subprocess）。"""
    args = [str(tool), "-a", "-f", "-i", "-C", "-e", str(elf)] + list(addrs)
    if runner is not None:
        text = runner(args)
    else:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError(TOOL_EXIT % (r.returncode, (r.stderr or r.stdout).strip()[:200]))
        text = r.stdout
    out, cur = {}, None
    rows = [l for l in text.splitlines() if l.strip()]
    i = 0
    while i < len(rows):
        row = rows[i].strip()
        if re.fullmatch(r"0x[0-9a-fA-F]+", row):
            cur = "0x%08x" % int(row, 16)
            out[cur] = []
            i += 1
            continue
        if cur is None or i + 1 >= len(rows):
            break
        func, loc = row, rows[i + 1].strip()
        i += 2
        path, line = _split_location(loc)
        if func != "??" and path != "??":
            out[cur].append({"func": func, "file": path, "line": line, "inlined": True})
    for frames in out.values():
        if frames:
            frames[-1]["inlined"] = False          # 最後一組是真正包著它的函式，前面的是內聯進來的
    return {a: f for a, f in out.items() if f}


def decode_panic(firmware_dir, lines, tool=None, timeout=TOOL_TIMEOUT_S, runner=None):
    """當機摘要行 → decoded：{"state", "reason", "app", "elf", "addrs", "frames"}。會跑外部程式（阻塞），在背景執行緒呼叫。從不丟例外。
    frames：每個位址一組 {"addr", "func", "file", "line", "inlined"}（位址順序：pc、回溯）；沒解出來的位址沒有 frame，addrs 仍列著原始位址。"""
    p = parse_panic(lines)
    addrs = addresses(p)
    res = {"state": FAILED, "reason": None, "app": p["app"], "elf": None, "addrs": addrs, "frames": []}
    try:
        if not addrs:
            res.update(state=NO_ADDR, reason="當機摘要裡沒有位址可以解")
            return res
        prefix = (p["app"] or "").lower()
        if len(prefix) < MIN_PREFIX:
            res.update(state=NO_APP, reason="當機摘要沒有 app sha（舊韌體或沒有 ELF 身分），不知道要用哪一版的 ELF")
            return res
        elf = find_elf(firmware_dir, prefix)
        if elf is None:
            res.update(state=NO_ELF, reason="沒有 app=%s 的 ELF（那一版公告時沒有存符號檔，或已被清掉）" % prefix)
            return res
        res["elf"] = elf.stem
        actual = file_sha256(elf)
        if not actual.startswith(prefix):
            res.update(state=MISMATCH, reason="存的 ELF（%s）內容的 sha256 是 %s…，和當機的 app=%s 不符（檔案被換過或壞了）" % (elf.name, actual[:12], prefix))
            return res
        tool = tool or find_addr2line()
        if not tool:
            res.update(state=NO_TOOL, reason="找不到 %s（設定 addr2line、放進 PATH，或安裝 ESP-IDF 的工具鏈）" % TOOL)
            return res
        decoded = run_addr2line(tool, elf, addrs, timeout, runner)
        for a in addrs:
            for f in decoded.get(a, []):
                res["frames"].append(dict(f, addr=a))
        res["state"] = OK if res["frames"] else FAILED
        if not res["frames"]:
            res["reason"] = NO_FRAMES
        return res
    except Exception as e:  # noqa: BLE001 解碼壞了不能讓當機紀錄不見
        res.update(state=FAILED, reason=FAILED_WHY % str(e)[:200])
        return res


def _after(fmt, text):
    """The values of the two-part format `fmt` (its last one is %s) in `text`, or None when the text was not written with it."""
    m = re.fullmatch(re.escape(fmt).replace("%d", r"(-?\d+)").replace("%s", "(.*)"), text, re.S)
    return m.groups() if m else None


def reason_text(decoded, lang=None):
    """Why a crash was not decoded, in the reader's language, or None when it was. A record keeps the `state`, which is the code; only "failed" needs its stored `reason` too."""
    state, stored = decoded.get("state"), decoded.get("reason") or ""
    if state == OK:
        return None
    if state in (NO_ADDR, NO_APP, NO_ELF, NO_TOOL, MISMATCH):
        return msg.say(msg.T("crash." + state, app=decoded.get("app") or "?", tool=TOOL), lang)
    if stored in (NO_FRAMES, BAD_CHIP):
        return msg.say(msg.T("crash.no_frames" if stored == NO_FRAMES else "crash.bad_chip"), lang)
    if state != FAILED:                       # a state of a newer Hub: its text is shown as it was stored
        return stored or None
    why = (_after(FAILED_WHY, stored) or (stored or str(state),))[0]
    tool = _after(TOOL_EXIT, why)
    return msg.say(msg.T("crash.failed", why=msg.T("crash.tool_exit", code=tool[0], why=tool[1]) if tool else why), lang)


# ---------------------------------------------------------------- IDF 序列埠當機文字（收成上面那種摘要，再走 decode_panic）

# 這一整類不走 S3 的 addr2line。沒有在文字裡出現就照 S3，不為單一板子另開路。
_UNSUPPORTED_CHIPS = ("esp32c3", "esp32c5", "esp32c6", "esp32c61", "esp32h2", "esp32h4", "esp32p4")
BAD_CHIP = "不支援這種晶片，沒有對應的 addr2line（位址留著）"      # a stored `reason`, like FAILED_WHY
_ELF_SHA_LINE = re.compile(r"ELF file SHA256:\s*([0-9a-fA-F]{64})\b")
_REG_PC = re.compile(r"\bPC\s*:\s*(0x[0-9a-fA-F]+)")
_ABORT_PC = re.compile(r"abort\(\) was called at PC\s+(0x[0-9a-fA-F]+)")
_BT_PAIR = re.compile(r"(0x[0-9a-fA-F]+):(0x[0-9a-fA-F]+)")


def _unsupported_chip(text):
    low = str(text or "").lower()
    return any(name in low for name in _UNSUPPORTED_CHIPS)


def _idf_panic_span(lines):
    """當機區塊：[起點, 終點)。起點是 Guru Meditation Error 或 abort()；終點是 Rebooting...，沒有則是下一條 ESP-ROM:。"""
    start = None
    for i, line in enumerate(lines):
        if "Guru Meditation Error" in line or "abort()" in line:
            start = i
            break
    if start is None:
        return None, None
    for j in range(start + 1, len(lines)):
        if "Rebooting..." in lines[j]:
            return start, j
    for j in range(start + 1, len(lines)):
        if "ESP-ROM:" in lines[j]:
            return start, j
    return start, len(lines)


def parse_idf_panic(text):
    """IDF 序列埠當機文字 → 與 parse_panic 相同的欄位。

    app 是區塊結束前最後一筆「ELF file SHA256」的完整 64 字小寫 sha（結束之後的不算）。
    pc 是暫存器列的 PC，沒有則用 abort() 那一行的 PC。回溯只留 Backtrace 裡 PC:SP 的 PC。
    """
    out = {"task": None, "cause": None, "cause_name": None, "pc": None, "vaddr": None, "reset": None, "app": None, "bt": [], "corrupted": False}
    lines = str(text or "").splitlines()
    start, end = _idf_panic_span(lines)
    if start is None:
        return out
    for line in lines[:end]:
        m = _ELF_SHA_LINE.search(line)
        if m:
            out["app"] = m.group(1).lower()
    reg_pc = abort_pc = None
    in_bt = False
    for line in lines[start:end]:
        if not in_bt and "Backtrace:" in line:
            in_bt = True
        if in_bt:
            pairs = _BT_PAIR.findall(line)
            if "Backtrace:" not in line and not pairs:
                in_bt = False
            else:
                out["bt"].extend(pc.lower() for pc, _sp in pairs)
                out["corrupted"] = out["corrupted"] or "CORRUPTED" in line.upper()
                continue
        if reg_pc is None:
            m = _REG_PC.search(line)
            if m:
                reg_pc = m.group(1).lower()
        if abort_pc is None:
            m = _ABORT_PC.search(line)
            if m:
                abort_pc = m.group(1).lower()
    out["pc"] = reg_pc or abort_pc
    return out


def _idf_summary_lines(parsed):
    """收成 parse_panic 讀得懂的摘要行，好讓 decode_panic 走原來的查 ELF 與 addr2line。"""
    parts = ["task=idf", "cause=0", "panic"]
    if parsed.get("pc"):
        parts.append("pc=%s" % parsed["pc"])
    if parsed.get("app"):
        parts.append("app=%s" % parsed["app"])
    lines = [" ".join(parts)]
    if parsed.get("bt"):
        line = "bt " + " ".join(parsed["bt"])
        if parsed.get("corrupted"):
            line += " (corrupted)"
        lines.append(line)
    return lines


def decode_idf_panic(firmware_dir, text, tool=None, timeout=TOOL_TIMEOUT_S, runner=None):
    """序列埠上的 IDF 當機文字 → 與 decode_panic 相同的結果。解析後只呼叫 decode_panic。

    文字裡出現不支援的那一類晶片就不解（frames 空、addrs 留著、不跑 addr2line）。沒寫晶片就照 S3。
    """
    parsed = parse_idf_panic(text)
    if _unsupported_chip(text):
        return {"state": FAILED, "reason": BAD_CHIP,
                "app": parsed.get("app"), "elf": None, "addrs": addresses(parsed), "frames": []}
    return decode_panic(firmware_dir, _idf_summary_lines(parsed), tool=tool, timeout=timeout, runner=runner)
