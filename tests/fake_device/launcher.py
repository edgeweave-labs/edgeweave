"""啟動器型裝置的 app 註冊表：和玩具啟動器同一套語意（recovery/main/slots_table.c）。

8 格、first-fit、4K 對齊；切換只改選擇不搬資料；刪除抹除並回收。
玩具的區網 API（recovery/main/lan_api.c）是這份語意的線路形狀：`make_handler`
把同一個註冊表掛上 HTTP，測試的假啟動器和節點共用這一份，不複製兩份。
"""

GRID_START = 0x10000
GRID_END = 0x660000
MAX_SLOTS = 8

OK = "ok"


def _is_hex64(value):
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        bytes.fromhex(value)
    except ValueError:
        return False
    return True


class LauncherRegistry:
    def __init__(self, grid_size=GRID_END - GRID_START):
        self.grid_size = grid_size
        self.apps = {}
        self.active = None
        self.seq = 0

    def _used(self):
        return [(a["offset"], a["size"]) for a in self.apps.values()]

    def _alloc(self, size):
        size = (size + 0xFFF) & ~0xFFF
        cur = 0
        for _ in range(len(self._used()) + 1):
            nxt = cur
            for off, used in self._used():
                if cur < off + used and off < cur + size and off + used > nxt:
                    nxt = off + used
            if nxt == cur:
                break
            cur = (nxt + 0xFFF) & ~0xFFF
            if cur >= self.grid_size:
                return None
        if size > self.grid_size - cur:
            return None
        return cur

    def free(self):
        return self.grid_size - sum(a["size"] for a in self.apps.values())

    def install(self, size, sha256, name="", version="", source=""):
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            return {"ok": False, "code": "bad_args", "message": "size must be a positive int"}
        if not _is_hex64(sha256):
            return {"ok": False, "code": "bad_args", "message": "sha256 must be 64 hex chars"}
        if len(self.apps) >= MAX_SLOTS:
            return {"ok": False, "code": "no_space", "message": "launcher has no slot space left"}
        off = self._alloc(size)
        if off is None:
            return {"ok": False, "code": "no_space", "message": "launcher has no slot space left"}
        self.seq += 1
        rid = "a%d" % self.seq
        self.apps[rid] = {"id": rid, "name": name or rid, "version": version or "",
                          "source": source or "", "size": (size + 0xFFF) & ~0xFFF,
                          "sha256": sha256, "offset": off}
        self.active = rid
        return {"ok": True, "id": rid}

    def list_apps(self):
        return {"apps": [dict(self.apps[k]) for k in sorted(self.apps)],
                "active": self.active, "free": self.free()}

    def switch(self, rid):
        if rid not in self.apps:
            return {"ok": False, "code": "not_found", "message": "no such app: %s" % rid}
        self.active = rid
        return {"ok": True}

    def remove(self, rid):
        if rid not in self.apps:
            return {"ok": False, "code": "not_found", "message": "no such app: %s" % rid}
        del self.apps[rid]
        if self.active == rid:
            self.active = None
        return {"ok": True, "free": self.free()}


def make_handler(registry):
    """照 lan_api.c 合約的 HTTP handler 類別：GET /api/apps，POST /api/install|switch|delete。"""
    import json
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, code, doc):
            if isinstance(doc, str):
                body = doc.encode()
                ctype = "text/plain"
            else:
                body = json.dumps(doc).encode()
                ctype = "application/json"
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if length <= 0 or length > 4096:
                return None
            try:
                return json.loads(self.rfile.read(length).decode())
            except ValueError:
                return None

        def do_GET(self):
            if self.path != "/api/apps":
                return self._json(404, {})
            out = registry.list_apps()
            out["active"] = out["active"] or ""
            return self._json(200, out)

        def do_POST(self):
            doc = self._body()
            if doc is None:
                return self._json(400, {})
            if self.path == "/api/install":
                size = doc.get("size")
                r = registry.install(size, doc.get("sha256", ""), doc.get("name") or "",
                                     doc.get("version") or "", doc.get("source") or "")
                if r["ok"]:
                    return self._json(202, {"id": r["id"]})
                if r["code"] == "no_space":
                    return self._json(500, {"code": "no_space"})
                return self._json(400, {})
            rid = doc.get("id")
            if self.path == "/api/switch":
                r = registry.switch(rid)
                return self._json(200 if r["ok"] else 404, {"ok": r["ok"]})
            if self.path == "/api/delete":
                r = registry.remove(rid)
                if r["ok"]:
                    return self._json(200, {"ok": True, "free": r["free"]})
                return self._json(404, {})
            return self._json(404, {})

    return Handler
