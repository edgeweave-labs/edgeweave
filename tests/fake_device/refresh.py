"""電子紙的「沒變就不刷新」與局部刷新的決策：C 的 firmware/node_core/node_refresh.c（build/libnode_refresh.so）的 ctypes 包裝。

規則全在那份 C（節點核心用的就是它，兩邊的決定一定一樣）；這裡只做資料轉換。
"""
import ctypes
import os
from pathlib import Path

import sdk_path  # noqa: F401  (says where the built files are: EDGEWEAVE_BUILD)

LIB_PATH = Path(os.environ["EDGEWEAVE_BUILD"]) / "libnode_refresh.so"

REFRESH = {"auto": 0, "full": 1, "partial": 2, "ambient": 3}         # NODE_REFRESH_* (the contract RefreshMode in the same order)
STRENGTH = {"auto": 0, "ambient": 1, "partial": 2, "full": 3}        # when one round has several shows, the strongest wins (node_core refresh_stronger)
MODES = {1: "skip", 2: "full", 3: "partial"}                         # NODE_PRESENT_*
WHY = ["forced_full", "no_baseline", "unchanged", "no_partial", "forced_partial", "over_half", "partial", "clean", "piggyback", "debt"]   # NODE_WHY_*
TILE = 16                                                            # NODE_GHOST_TILE：殘影債的格子邊長
MAX_TILES = 1500                                                     # NODE_GHOST_MAX_TILES
MARKER_SIZE = 10                                                     # firmware/node_core 的 MARKER_SIZE（離線標記）


class Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("w", ctypes.c_int), ("h", ctypes.c_int)]

    def tuple(self):
        return (self.x, self.y, self.w, self.h)


class _In(ctypes.Structure):
    _fields_ = [("req", ctypes.c_int), ("have_baseline", ctypes.c_int), ("changed", Rect), ("width", ctypes.c_int), ("height", ctypes.c_int),
                ("ghost_low", ctypes.c_uint), ("ghost_hard", ctypes.c_uint), ("ghost_max", ctypes.c_uint), ("ghost_touched", ctypes.c_uint),
                ("big_pct", ctypes.c_uint), ("partial_clean", ctypes.c_int), ("partial_area_pct", ctypes.c_uint), ("clean_fast", ctypes.c_int)]


class _Plan(ctypes.Structure):
    _fields_ = [("mode", ctypes.c_int), ("rect", Rect), ("why", ctypes.c_int), ("fast", ctypes.c_int), ("area_pct", ctypes.c_uint), ("ghost_max", ctypes.c_uint)]


class Ghost(ctypes.Structure):
    """node_ghost：殘影債的帳本（C 的結構，所有加減都是 C 的函式）。"""
    _fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int), ("cols", ctypes.c_int), ("rows", ctypes.c_int), ("debt", ctypes.c_uint16 * MAX_TILES)]

    @classmethod
    def new(cls, width, height):
        g = cls()
        if lib().node_ghost_init(ctypes.byref(g), width, height) != 0:
            raise ValueError("螢幕太大，帳本放不下")
        return g

    def tile(self, col, row):
        return self.debt[row * self.cols + col]

    def clear_rect(self, r):
        lib().node_ghost_clear_rect(ctypes.byref(self), ctypes.byref(Rect(*r)))

    def add_diff(self, old, new, box):
        lib().node_ghost_add_diff(ctypes.byref(self), bytes(old), bytes(new), ctypes.byref(Rect(*box)))

    def add_diff_packed(self, old_packed, bpp, new, box):
        lib().node_ghost_add_diff_packed(ctypes.byref(self), bytes(old_packed), bpp, bytes(new), ctypes.byref(Rect(*box)))

    def add_rect(self, r):
        lib().node_ghost_add_rect(ctypes.byref(self), ctypes.byref(Rect(*r)))

    def fill(self, debt):
        lib().node_ghost_fill(ctypes.byref(self), debt)

    def summary(self, touched):
        a, t = ctypes.c_uint(), ctypes.c_uint()
        lib().node_ghost_summary(ctypes.byref(self), ctypes.byref(Rect(*touched)), ctypes.byref(a), ctypes.byref(t))
        return a.value, t.value

    def pack(self):
        L = lib()
        buf = ctypes.create_string_buffer(L.node_ghost_bytes(ctypes.byref(self)))
        L.node_ghost_pack(ctypes.byref(self), buf)
        return buf.raw

    def unpack(self, data):
        return lib().node_ghost_unpack(ctypes.byref(self), bytes(data), len(data))

    def max(self):
        return max(self.debt[:self.cols * self.rows] or [0])


_lib = None


def lib():
    global _lib
    if _lib is None:
        L = ctypes.CDLL(str(LIB_PATH))
        L.node_refresh_decide.argtypes = [ctypes.POINTER(_In)]
        L.node_refresh_decide.restype = _Plan
        L.node_fb_diff.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(Rect)]
        L.node_fb_diff.restype = ctypes.c_size_t
        L.node_fb_diff_packed.argtypes = [ctypes.c_char_p, ctypes.c_uint, ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(Rect)]
        L.node_fb_diff_packed.restype = ctypes.c_size_t
        L.node_rect_union.argtypes = [ctypes.POINTER(Rect), ctypes.POINTER(Rect)]
        L.node_rect_union.restype = Rect
        gp = ctypes.POINTER(Ghost)
        L.node_ghost_init.argtypes = [gp, ctypes.c_int, ctypes.c_int]
        L.node_ghost_bytes.argtypes = [gp]
        L.node_ghost_bytes.restype = ctypes.c_size_t
        L.node_ghost_pack.argtypes = [gp, ctypes.c_char_p]
        L.node_ghost_unpack.argtypes = [gp, ctypes.c_char_p, ctypes.c_size_t]
        L.node_ghost_fill.argtypes = [gp, ctypes.c_uint]
        L.node_ghost_clear_rect.argtypes = [gp, ctypes.POINTER(Rect)]
        L.node_ghost_add_diff.argtypes = [gp, ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(Rect)]
        L.node_ghost_add_diff_packed.argtypes = [gp, ctypes.c_char_p, ctypes.c_uint, ctypes.c_char_p, ctypes.POINTER(Rect)]
        L.node_ghost_add_rect.argtypes = [gp, ctypes.POINTER(Rect)]
        L.node_ghost_summary.argtypes = [gp, ctypes.POINTER(Rect), ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        L.node_ghost_limit.argtypes = [ctypes.c_uint, ctypes.c_uint]
        L.node_ghost_limit.restype = ctypes.c_uint
        _lib = L
    return _lib


def diff(old, new, width, height):
    """兩張畫面（每像素 1 byte）差在哪：(不同的像素數, (x, y, w, h))；沒有差異＝(0, (0, 0, 0, 0))。"""
    box = Rect()
    n = lib().node_fb_diff(bytes(old), bytes(new), width, height, ctypes.byref(box))
    return n, box.tuple()


def diff_packed(old_packed, bpp, new, width, height):
    box = Rect()
    n = lib().node_fb_diff_packed(bytes(old_packed), bpp, bytes(new), width, height, ctypes.byref(box))
    return n, box.tuple()


def union(a, b):
    ra, rb = Rect(*a), Rect(*b)
    return lib().node_rect_union(ctypes.byref(ra), ctypes.byref(rb)).tuple()


def marker_rect(width, height):
    """離線標記占的位置（和 node_core 的 marker_rect 一樣）；螢幕比標記小就是空的。"""
    if width - 12 < 0 or height < 2 + MARKER_SIZE:
        return (0, 0, 0, 0)
    return (width - 12, 2, MARKER_SIZE, MARKER_SIZE)


def limit(base, pct):
    """門檻的比例縮放（「殘影清除」少／平衡／多＝200／100／50）。"""
    return int(lib().node_ghost_limit(base, pct))


def decide(req, have_baseline, changed, width, height, ghost_hard, ghost_low=0, ghost_max=0, ghost_touched=0, big_pct=0, partial_clean=False,
           partial_area_pct=0, clean_fast=False):
    """照 node_refresh_decide 的規則決定：回傳 {"mode": "skip"|"full"|"partial", "rect": (x, y, w, h), "why": 名字, "fast": 清殘影用快速整頁, "area_pct": 改變外框佔整頁幾％, "ghost_max": 全螢幕最大的債}。
    ghost_hard＝0 是不支援局部的板子；ghost_max／ghost_touched 是 Ghost.summary 的結果。"""
    i = _In(REFRESH[req], 1 if have_baseline else 0, Rect(*changed), width, height, ghost_low or 0, ghost_hard or 0, ghost_max, ghost_touched, big_pct or 0,
            1 if partial_clean else 0, partial_area_pct or 0, 1 if clean_fast else 0)
    p = lib().node_refresh_decide(ctypes.byref(i))
    return {"mode": MODES[p.mode], "rect": p.rect.tuple(), "why": WHY[p.why], "fast": bool(p.fast), "area_pct": p.area_pct, "ghost_max": p.ghost_max}


POLICY_FIELDS = ("partial_max", "partial_budget_pct", "full_after_s",
                 "ghost_hard", "ghost_low", "partial_area_pct", "clean_fast")   # 刷新政策欄位（兩個世代的欄位名全在這裡）


def generation(spec):
    """規格宣告刷新政策的世代：ghost（ghost_hard 殘影債）／count（partial_max 連續局部次數）／None（兩種都沒宣告，只整頁）。
    兩種同時宣告回 "mixed"：契約裡沒有這種板子，套用哪套規則都沒有依據，呼叫端必須拒絕、不能猜。"""
    g = spec.get("ghost_hard") is not None
    c = spec.get("partial_max") is not None
    return "mixed" if g and c else "ghost" if g else "count" if c else None


def decide_count(req, have_baseline, changed, width, height, partial_max, partial_n=0, partial_clean=False,
                 partial_area_pct=0, partial_budget_pct=0, area_acc=0, full_after_s=0, since_full_s=0, clean_fast=False):
    """舊世代（partial_max「連續局部次數」制，2026-11-24 之前的 node_refresh.c）的決策，純函式移植：規則順序與舊 C 一致
    （forced_full → no_baseline → unchanged／clean → no_partial → forced_partial → over_half → aged → cap → budget → partial）。
    與舊 C 的差異只有互動延後（quiet_after_ms）：那是 Metalio 後來加的輸入時間機制，count 世代的裝置規格沒有這個欄位，
    這裡也沒有輸入時間紀錄，故恆不延後。回傳與 decide() 相同的形狀，外加 partial_n（這次之後的連續局部次數）。"""
    whole = (0, 0, width, height)
    screen = width * height
    a = changed[2] * changed[3] if changed[2] > 0 and changed[3] > 0 else 0
    a_pct = 100 * a // screen if screen else 0

    def full(why, fast=False):
        return {"mode": "full", "rect": whole, "why": why, "fast": fast, "area_pct": a_pct, "ghost_max": 0, "partial_n": 0}

    if req == "full":
        return full("forced_full")
    if not have_baseline:
        return full("no_baseline")
    if a == 0:
        if partial_clean and partial_n > 0:
            return full("clean", bool(clean_fast))
        return {"mode": "skip", "rect": (0, 0, 0, 0), "why": "unchanged", "fast": False, "area_pct": 0, "ghost_max": 0, "partial_n": partial_n}
    if not partial_max:
        return full("no_partial")
    if req == "partial":
        return {"mode": "partial", "rect": tuple(changed), "why": "forced_partial", "fast": False, "area_pct": a_pct, "ghost_max": 0, "partial_n": partial_n + 1}
    if 100 * a > (partial_area_pct or 50) * screen:
        return full("over_half")
    if full_after_s and since_full_s >= full_after_s:
        return full("aged")
    if partial_n >= partial_max:
        return full("cap", bool(clean_fast))
    if partial_budget_pct and 100 * area_acc >= partial_budget_pct * screen:
        return full("budget", bool(clean_fast))
    return {"mode": "partial", "rect": tuple(changed), "why": "partial", "fast": False, "area_pct": a_pct, "ghost_max": 0, "partial_n": partial_n + 1}
