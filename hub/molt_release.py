"""Molt 版本轉換層（GitHub release → Hub 公告）。

版號規則和 Molt 的 `ota_version.hpp` 同步（dotted numeric、容忍前導 v 與尾綴、只比前三段、
缺段當 0、第四段之後看不見、任一邊無法解析就不算新版）。裝置端用 Molt C++ 判映像；
Hub 端用這裡判「要不要推」：只有 release 明確比裝置新才推（避免把舊版蓋回去，也避免
無法解析的版本觸發無限重刷）。

裝置跑開發版（git-sha，例如 `git-97342cc`，無法解析）時一律不推：第一次 Molt 韌體
一定走 USB 燒（板子本來就還沒有 OTA 寫入器），之後跑 release 版才進 OTA 循環。
"""
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

from hub import msg


class MoltReleaseError(msg.Worded):
    pass


def _components(version):
    """解析出 (major, minor, patch)，失敗回傳 None。只看前三段、缺段補 0。"""
    s = version.strip() if isinstance(version, str) else ""
    if s[:1] in ("v", "V"):
        s = s[1:]
    parts = s.split(".")
    if not parts or not parts[0]:
        return None
    out = []
    for p in parts[:3]:
        digits = ""
        for ch in p:
            if ch.isdigit():
                digits += ch
            else:
                break
        if not digits:
            return None
        out.append(int(digits))
    while len(out) < 3:
        out.append(0)
    return tuple(out)


def compare_versions(a, b):
    """<0 表示 a 較舊，0 相等，>0 較新；任一邊無法解析就當相等（由 is_newer 把關）。"""
    pa, pb = _components(a), _components(b)
    if pa is None or pb is None:
        return 0
    return (pa > pb) - (pa < pb)


def is_newer(candidate, running):
    """candidate 嚴格比 running 新才 True；任一邊無法解析都是 False。"""
    pa, pb = _components(candidate), _components(running)
    if pa is None or pb is None:
        return False
    return pa > pb


def is_release_version(version):
    """版號是不是 Hub 比得出新舊的正式版號（dotted numeric，例如 v0.2.8）。git-<hash>、unknown 這類開發版號回 False：
    跑這種版號的裝置之後不會再收到任何 OTA（is_newer 一律 False）。"""
    return _components(version) is not None


def _run_gh(args, runner=None):
    if runner is not None:
        return runner(args)
    try:
        r = subprocess.run(["gh"] + args, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise MoltReleaseError(msg.M("molt.gh_missing", err=e)) from None
    if r.returncode != 0:
        raise MoltReleaseError(msg.M("molt.gh_failed", err=r.stderr.strip() or r.stdout.strip() or r.returncode))
    return r.stdout


def fetch_release(owner_repo, tag=None, runner=None):
    """讀 GitHub release（latest 或指定 tag）：回傳 {tag, assets:[{name, size}]}。
    runner(args) 方便測試灌假資料；正式走 `gh api`（沿用本機登入，不經手 token）。"""
    if tag:
        api = "repos/%s/releases/tags/%s" % (owner_repo, tag)
    else:
        api = "repos/%s/releases/latest" % owner_repo
    try:
        d = json.loads(_run_gh(["api", api], runner))
        assets = [{"name": a["name"], "size": int(a.get("size") or 0)}
                  for a in d.get("assets", []) if isinstance(a, dict) and a.get("name")]
        return {"tag": d["tag_name"], "assets": assets}
    except (ValueError, KeyError, TypeError) as e:
        raise MoltReleaseError(msg.M("molt.bad_release", err=e)) from None


def pick_asset(release, suffix=".bin"):
    """按檔名尾綴選映像；沒有就報錯（不猜）。"""
    for a in release.get("assets", []):
        if a["name"].endswith(suffix):
            return a
    raise MoltReleaseError(msg.M("molt.no_image", tag=release.get("tag"), suffix=suffix))


def app_image_info(data):
    """從 ESP-IDF 應用映像的 esp_app_desc_t 讀出 (專案名, 版本)；不是應用映像就丟 MoltReleaseError。
    位移和 Molt 的 ota_image.hpp 一樣（實際建出來的映像量過）：0xE9 在 0、描述符魔術字 0xABCD5432 在 32、版本在 48、專案名在 80。"""
    if len(data) < 112 or data[0] != 0xE9:
        raise MoltReleaseError(msg.M("molt.not_image"))
    if data[32:36] != bytes((0x32, 0x54, 0xCD, 0xAB)):
        raise MoltReleaseError(msg.M("molt.no_desc"))
    def text(b):
        return b.split(b"\0", 1)[0].decode("ascii", "replace")
    return text(data[80:112]), text(data[48:80])


def latest_name(board):
    return "latest-%s.json" % board


def write_latest(fwdir, version, data, board, drill=False):
    """寫 latest-<board>.json＋映像檔（和 `weave device ota publish` 同一格式）。
    board 是板子 id（boards/*.toml 的 id）：Hub 只把這份推給宣告同一個 board 的節點。
    drill＝演練公告（`weave device ota publish --drill`）：公告檔多一個 drill:true，Hub 才會推它（見 hub/firmware.py）。"""
    fwdir = Path(fwdir)
    fwdir.mkdir(parents=True, exist_ok=True)
    dst = fwdir / ("%s-%s.bin" % (board, version))
    dst.write_bytes(data)
    meta = {"board": board, "version": version, "file": dst.name, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "published_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if drill:
        meta["drill"] = True
    tmp = fwdir / (latest_name(board) + ".tmp")      # 先寫暫存再換名：Hub 一直盯著這個檔，不能讓它讀到寫到一半的 json
    tmp.write_text(json.dumps(meta, indent=1))
    os.replace(tmp, fwdir / latest_name(board))
    return meta


def _download(owner_repo, release, asset, runner=None):
    """release 的一個資產的內容（bytes）；大小對不上 release 記載就丟 MoltReleaseError。"""
    if runner is not None:
        data = runner(["download", release["tag"], asset["name"]])
        if not isinstance(data, (bytes, bytearray)):
            raise MoltReleaseError(msg.M("molt.runner_bytes"))
        data = bytes(data)
    else:
        import tempfile
        with tempfile.TemporaryDirectory(prefix="molt-asset-") as tmp:
            r = subprocess.run(["gh", "release", "download", release["tag"], "--repo", owner_repo,
                                "--pattern", asset["name"], "--dir", tmp, "--clobber"],
                               capture_output=True, text=True, timeout=300)
            if r.returncode != 0:
                raise MoltReleaseError(msg.M("molt.download_failed", err=r.stderr.strip() or r.returncode))
            got = list(Path(tmp).glob("*"))
            if not got:
                raise MoltReleaseError(msg.M("molt.no_download"))
            data = got[0].read_bytes()
    if asset["size"] and len(data) != asset["size"]:
        raise MoltReleaseError(msg.M("molt.wrong_size", got=len(data), want=asset["size"]))
    return data


def pick_elf_asset(release, image_asset):
    """release 裡這個映像的 ELF（符號檔）資產：和映像同名的 .elf；沒有同名的、而整個 release 只有一個 .elf 就用它；其他情況（沒有、或猜不準）回 None。"""
    elfs = [a for a in release.get("assets", []) if a["name"].endswith(".elf")]
    stem = image_asset["name"].rsplit(".", 1)[0]
    same = [a for a in elfs if a["name"] == stem + ".elf"]
    if same:
        return same[0]
    return elfs[0] if len(elfs) == 1 else None


def publish_from_github(owner_repo, state_dir, board, tag=None, asset_suffix=".bin", runner=None, project=None, elf=None):
    """從 GitHub release 發布：抓 release→下載映像→寫 latest-<board>.json。回傳 meta。
    project 給了就檢查映像的 IDF 專案名要相符（不符不公告：下載到別種板子的映像）。
    符號檔（ELF）：release 有 .elf 資產就一起抓、存進 <state>/firmware/symbols/（hub/crashdecode.py，sha256 要對得上映像）；沒有、下載失敗、對不上都只在 meta["symbols"] 說原因，不擋公告。
    elf：本機的 ELF 路徑（release 沒附 ELF 時自己給）。"""
    from hub import crashdecode
    release = fetch_release(owner_repo, tag, runner)
    asset = pick_asset(release, asset_suffix)
    data = _download(owner_repo, release, asset, runner)
    if project is not None:
        got, _ver = app_image_info(data)
        if got != project:
            raise MoltReleaseError(msg.M("molt.wrong_project", got=got, want=project))
    fwdir = Path(state_dir) / "firmware"
    meta = write_latest(fwdir, release["tag"], data, board)
    elf_asset = None if elf else pick_elf_asset(release, asset)
    if elf is None and elf_asset is None:
        meta["symbols"] = {"state": "missing", "sha256": crashdecode.app_elf_sha(data),
                           "reason": msg.M("molt.no_elf", tag=release["tag"])}
        return meta
    import tempfile
    with tempfile.TemporaryDirectory(prefix="molt-elf-") as tmp:
        path = elf
        if path is None:
            try:
                dst = Path(tmp) / "symbols.elf"
                dst.write_bytes(_download(owner_repo, release, elf_asset, runner))
                path = dst
            except (MoltReleaseError, OSError, subprocess.SubprocessError) as e:
                meta["symbols"] = {"state": "missing", "sha256": crashdecode.app_elf_sha(data), "reason": msg.M("molt.elf_download_failed", err=e)}
                return meta
        meta["symbols"] = crashdecode.store_elf(fwdir, data, path, board, release["tag"])
    return meta


def should_update(running_version, latest_version):
    """Hub 推送前的版本判斷：release 明確比較新才推。"""
    return is_newer(latest_version, running_version)
