"""hub.launcher: 啟動器型裝置的 app 管理（Hub 當用戶端）。

不為個別玩法寫特例：Hub 只會呼叫啟動器的區網 JSON API（列出／安裝／切換／刪除），
玩法和自家 app 走同一條路。對應的板子能力是 `sys.launcher`（板子包宣告）。

Wire interface: contract capability `hub.launcher` (RPC to the Hub, cap `launcher`).
Replies carry `ok` + a stable `code` (devices-style); each surface translates from the code.
"""
import asyncio
import json
import urllib.error
import urllib.request

from link import message as M

READ_ONLY = {"list"}
TIMEOUT = 15.0


def _reply(ok, code=None, message="", **extra):
    out = {"ok": ok, "code": code, "message": message}
    out.update(extra)
    return out


def _check_url(url):
    if not isinstance(url, str) or not url.startswith(("http://", "https://")) or len(url) > 512:
        return "bad_args: launcher must be an http(s) URL"
    return None


def _check_sha(sha):
    if not isinstance(sha, str) or len(sha) != 64:
        return "bad_args: sha256 must be 64 hex chars"
    try:
        bytes.fromhex(sha)
    except ValueError:
        return "bad_args: sha256 must be 64 hex chars"
    return None


def _http(method, url, body=None, timeout=TIMEOUT):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode("utf-8", "replace")
        except Exception:
            return e.code, ""
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise ConnectionError(str(e)) from e


def _parse(status, text):
    try:
        doc = json.loads(text) if text else {}
    except ValueError:
        doc = {}
    return status, doc if isinstance(doc, dict) else {}


def _get(base, path):
    return _parse(*_http("GET", base.rstrip("/") + path))


def _post(base, path, body):
    return _parse(*_http("POST", base.rstrip("/") + path, body))


class Launcher:
    kind = "hub.launcher"
    bindable = False

    def __init__(self, hub, control):
        self.hub = hub
        self.c = control.c
        self.ck = control.ck
        self._tasks = set()

    # ------------------------------------------------------------------ RPC entry (hub.control's extensions hand requests here)

    def handle_rpc(self, ep, req):
        h = self.hub
        mdef = self.c["capabilities"]["hub.launcher"]["methods"].get(req["method"])
        err, args = None, {}
        if req["cap"] != "launcher":
            err = "no_such_capability: the Hub's capability for launchers is called launcher, not %s" % req["cap"]
        elif mdef is None:
            err = "no_such_method: hub.launcher has no method %s" % req["method"]
        else:
            try:
                args = self.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None:
            if req["method"] in READ_ONLY:
                allowed = h.policy.decide("read")[0] == "allow"
            else:
                allowed = h._permit(ep.name, "control", "hub.launcher", req["method"], "hub")
            if not allowed:
                err = "permission_denied: %s" % self.c["permissions"]["control"]
        if err is not None:
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error=err)
            return M.ACK_ACCEPTED
        task = asyncio.ensure_future(self._run(ep, req, args))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return M.ACK_ACCEPTED

    async def _run(self, ep, req, args):
        h = self.hub
        try:
            out = await asyncio.to_thread(self._call, req["method"], args)
            h._send_reply(ep.node_id, req["id"], h.hub_id, True, result=out)
        except Exception as e:  # noqa: BLE001  玩具不通不能讓 Hub 掛掉
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error="internal: %s" % e)

    def _call(self, method, args):
        base = args["launcher"].rstrip("/")
        if method == "list":
            err = _check_url(args["launcher"])
            if err:
                code, _, message = err.partition(": ")
                return _reply(False, code, message)
            return self._list(base)
        if method == "install":
            return self._install(base, args)
        if method == "switch":
            return self._switch(base, args)
        return self._remove(base, args)

    def _list(self, base):
        try:
            status, doc = _get(base, "/api/apps")
        except ConnectionError as e:
            return _reply(False, "unreachable", "launcher unreachable: %s" % e)
        if status != 200 or not isinstance(doc.get("apps"), list):
            return _reply(False, "refused", "launcher refused list (http %s)" % status)
        return _reply(True, None, "", apps=doc["apps"], active=doc.get("active"),
                      free=doc.get("free") if isinstance(doc.get("free"), int) else 0)

    def _install(self, base, args):
        for key in ("file", "size", "sha256"):
            if key not in args:
                return _reply(False, "bad_args", "install needs file, size and sha256")
        err = _check_url(args["launcher"]) or _check_url(args["file"])
        if err:
            code, _, message = err.partition(": ")
            return _reply(False, code, message)
        err = _check_sha(args["sha256"])
        if err:
            code, _, message = err.partition(": ")
            return _reply(False, code, message)
        if not isinstance(args["size"], int) or args["size"] <= 0:
            return _reply(False, "bad_args", "size must be a positive int")
        body = {"url": args["file"], "size": args["size"], "sha256": args["sha256"]}
        for key in ("name", "version", "source"):
            if args.get(key):
                body[key] = args[key]
        try:
            status, doc = _post(base, "/api/install", body)
        except ConnectionError as e:
            return _reply(False, "unreachable", "launcher unreachable: %s" % e)
        if status in (200, 202) and isinstance(doc.get("id"), str):
            return _reply(True, None, "", id=doc["id"])
        if status == 500 and doc.get("code") == "no_space":
            return _reply(False, "no_space", "launcher has no slot space left")
        if status == 500 and doc.get("code") == "busy":
            return _reply(False, "busy", "launcher is busy installing something else")
        return _reply(False, "refused", "launcher refused install (http %s)" % status)

    def _switch(self, base, args):
        if not args.get("id"):
            return _reply(False, "bad_args", "switch needs id")
        try:
            status, doc = _post(base, "/api/switch", {"id": args["id"]})
        except ConnectionError as e:
            return _reply(False, "unreachable", "launcher unreachable: %s" % e)
        if status == 200 and doc.get("ok") is True:
            return _reply(True, None, "")
        if status == 404:
            return _reply(False, "not_found", "no such app: %s" % args["id"])
        return _reply(False, "refused", "launcher refused switch (http %s)" % status)

    def _remove(self, base, args):
        if not args.get("id"):
            return _reply(False, "bad_args", "remove needs id")
        try:
            status, doc = _post(base, "/api/delete", {"id": args["id"]})
        except ConnectionError as e:
            return _reply(False, "unreachable", "launcher unreachable: %s" % e)
        if status == 200 and doc.get("ok") is True:
            free = doc.get("free") if isinstance(doc.get("free"), int) else 0
            return _reply(True, None, "", free=free)
        if status == 404:
            return _reply(False, "not_found", "no such app: %s" % args["id"])
        return _reply(False, "refused", "launcher refused remove (http %s)" % status)
