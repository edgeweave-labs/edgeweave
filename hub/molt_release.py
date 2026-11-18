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
import subprocess
import time
from pathlib import Path


class MoltReleaseError(Exception):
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


def _run_gh(args, runner=None):
    if runner is not None:
        return runner(args)
    try:
        r = subprocess.run(["gh"] + args, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise MoltReleaseError("跑不動 gh：%s" % e) from None
    if r.returncode != 0:
        raise MoltReleaseError("gh 失敗：%s" % (r.stderr.strip() or r.stdout.strip() or r.returncode))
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
        raise MoltReleaseError("release 資料看不懂：%s" % e) from None


def pick_asset(release, suffix=".bin"):
    """按檔名尾綴選映像；沒有就報錯（不猜）。"""
    for a in release.get("assets", []):
        if a["name"].endswith(suffix):
            return a
    raise MoltReleaseError("release %s 沒有尾綴 %s 的映像" % (release.get("tag"), suffix))


def write_latest(fwdir, version, data):
    """寫 latest.json＋映像檔（和 `weave device ota publish` 同一格式）。"""
    fwdir = Path(fwdir)
    fwdir.mkdir(parents=True, exist_ok=True)
    dst = fwdir / ("%s.bin" % version)
    dst.write_bytes(data)
    meta = {"version": version, "file": dst.name, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "published_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    (fwdir / "latest.json").write_text(json.dumps(meta, indent=1))
    return meta


def publish_from_github(owner_repo, state_dir, tag=None, asset_suffix=".bin", runner=None):
    """從 GitHub release 發布：抓 release→下載映像→寫 latest.json。回傳 meta。"""
    release = fetch_release(owner_repo, tag, runner)
    asset = pick_asset(release, asset_suffix)
    if runner is not None:
        data = runner(["download", release["tag"], asset["name"]])
        if not isinstance(data, (bytes, bytearray)):
            raise MoltReleaseError("測試 runner 該回傳映像 bytes")
        data = bytes(data)
    else:
        import tempfile
        with tempfile.TemporaryDirectory(prefix="molt-asset-") as tmp:
            r = subprocess.run(["gh", "release", "download", release["tag"], "--repo", owner_repo,
                                "--pattern", asset["name"], "--dir", tmp, "--clobber"],
                               capture_output=True, text=True, timeout=300)
            if r.returncode != 0:
                raise MoltReleaseError("下載映像失敗：%s" % (r.stderr.strip() or r.returncode))
            got = list(Path(tmp).glob("*"))
            if not got:
                raise MoltReleaseError("下載完找不到檔案")
            data = got[0].read_bytes()
    if asset["size"] and len(data) != asset["size"]:
        raise MoltReleaseError("映像大小 %d 和 release 記載 %d 對不上" % (len(data), asset["size"]))
    return write_latest(Path(state_dir) / "firmware", release["tag"], data)


def should_update(running_version, latest_version):
    """Hub 推送前的版本判斷：release 明確比較新才推。"""
    return is_newer(latest_version, running_version)
