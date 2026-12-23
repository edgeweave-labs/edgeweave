#!/usr/bin/env python3
"""OTA 演練用的壞映像：從一份好的建置映像做出三種壞法，給 `weave device ota publish --drill` 公告（docs/metalio-ota-drill.md 情境 2）。

  corrupt        中段翻位元（映像頭與專案名不動，Molt 判頭會放行），再照新的位元組重算全檔 sha256：
                 節點端的全檔 sha256 檢查會過，要到寫完之後 Molt 驗證映像自己的校驗才拒絕（finish 失敗）。
  wrong-project  只改映像描述符裡的專案名（那 32 個位元組）：Molt 在第一塊就拒絕（ESP_ERR_INVALID_VERSION），槽沒被抹。
  truncated      截掉尾巴：宣告的大小照實（就是截斷後的大小），寫得完但映像不完整，finish 的驗證拒絕。

輸出是映像本身加一個旁邊的 `<輸出>.drill.json`（記下種類、來源與結果的 sha256）；公告時有這個旁檔的映像一律要帶 --drill 才放行，
所以演練映像不會被當成正式版推出去。用法：

    /usr/bin/python3 tools/ota_drill.py corrupt|wrong-project|truncated <好映像> --out /var/tmp/drill-bad.bin
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

PREFIX_BYTES = 112                  # esp_image_header_t＋第一個段標頭＋描述符到專案名結尾（Molt 判頭看的範圍）
PROJECT_AT, PROJECT_LEN = 80, 32    # 專案名在描述符裡的位置（hub/molt_release.py app_image_info 同一組位移）
HASH_TAIL = 32                      # IDF 映像尾端附的 sha256
WRONG_NAME = b"edgeweave_drill_other"
KINDS = ("corrupt", "wrong-project", "truncated")


class DrillError(Exception):
    pass


def _check(data):
    if len(data) < PREFIX_BYTES + 4096 or data[0] != 0xE9:
        raise DrillError("這不像一份完整的 ESP 應用映像（開頭不是 0xE9，或小於 %d bytes）" % (PREFIX_BYTES + 4096))


def _meta(kind, source, bad):
    return {"drill": True, "kind": kind, "source_sha256": hashlib.sha256(source).hexdigest(),
            "sha256": hashlib.sha256(bad).hexdigest(), "size": len(bad)}


def corrupt(data):
    """中段翻 64 個位元組（XOR 0xFF）：離映像頭與尾端的雜湊都夠遠。回傳 (壞映像, 旁檔資料)。"""
    _check(data)
    at = (len(data) // 2) & ~0xF
    bad = bytearray(data)
    for i in range(at, min(at + 64, len(data) - HASH_TAIL)):
        bad[i] ^= 0xFF
    return bytes(bad), _meta("corrupt", data, bytes(bad))


def wrong_project(data):
    _check(data)
    bad = bytearray(data)
    bad[PROJECT_AT:PROJECT_AT + PROJECT_LEN] = WRONG_NAME.ljust(PROJECT_LEN, b"\0")
    return bytes(bad), _meta("wrong-project", data, bytes(bad))


def truncated(data):
    """砍掉約 1/16（至少 4 KB）的尾巴；頭還在，所以不是靠判頭而是靠驗證揪出來。"""
    _check(data)
    drop = max(4096, len(data) // 16)
    bad = data[:len(data) - drop]
    return bad, _meta("truncated", data, bad)


_MAKERS = {"corrupt": corrupt, "wrong-project": wrong_project, "truncated": truncated}


def write_drill_image(kind, src, out):
    """讀 src，寫壞映像到 out 與旁檔 out.drill.json；回傳旁檔資料。輸出不能是來源。"""
    src, out = Path(src), Path(out)
    if kind not in _MAKERS:
        raise DrillError("種類只有 %s" % "、".join(KINDS))
    if out.resolve() == src.resolve():
        raise DrillError("輸出不能是來源映像本身（會把好映像弄壞）")
    bad, meta = _MAKERS[kind](src.read_bytes())
    out.write_bytes(bad)
    Path(str(out) + ".drill.json").write_text(json.dumps(meta, indent=1))
    return meta


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("kind", choices=KINDS)
    ap.add_argument("image", help="好的建置映像")
    ap.add_argument("--out", required=True, help="壞映像的輸出路徑（旁邊另寫 <路徑>.drill.json）")
    a = ap.parse_args(argv)
    try:
        meta = write_drill_image(a.kind, a.image, a.out)
    except (DrillError, OSError) as e:
        print("錯誤：%s" % e, file=sys.stderr)
        return 1
    print("%s：%d bytes，sha256 %s…（公告時要加 --drill，版號用 drill-…）" % (a.kind, meta["size"], meta["sha256"][:16]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
