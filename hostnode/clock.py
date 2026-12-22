"""sys.clock 的提供者核心（Hub 這一側）：把一個 UTC 秒數換成契約要的欄位。純標準函式庫、沒有狀態。

裝置端（firmware/idf/metalio/main/clock_main.cpp）算同一組欄位；兩邊的欄位定義只有契約（contract/capabilities.toml 的 sys.clock）一份：
epoch＝UTC 秒、tz_offset_min＝東為正、y／mo／d／h／mi／s 是換成該時區的本地時間、wday 0＝星期日。
"""
import time


def fields(epoch, tz_offset_min, source="host"):
    """epoch（UTC 秒）與時區偏移（分鐘）→ sys.clock.now 的回覆。"""
    epoch = int(epoch)
    t = time.gmtime(epoch + int(tz_offset_min) * 60)
    return {"epoch": epoch, "tz_offset_min": int(tz_offset_min), "y": t.tm_year, "mo": t.tm_mon, "d": t.tm_mday,
            "h": t.tm_hour, "mi": t.tm_min, "s": t.tm_sec, "wday": (t.tm_wday + 1) % 7, "source": source}


def host_now(wall=time.time):
    """主機現在的時間（用主機自己的時區）。"""
    epoch = int(wall())
    return fields(epoch, time.localtime(epoch).tm_gmtoff // 60, "host")
