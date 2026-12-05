"""weave launch — 啟動器型裝置的 app 管理（和工作台啟動器頁打同一個 Hub RPC，hub.launcher）。

不為個別玩法寫特例：玩法和自家 app 都是啟動器上的一格，用同一套列出／安裝／切換／刪除，
經啟動器的區網 JSON API（Hub 當用戶端）。

    weave launch list --launcher http://192.0.2.100 [--json]
    weave launch install --launcher URL --file URL --size BYTES --sha256 HEX [--name N --version V --source S]
    weave launch switch --launcher URL --id <app id>
    weave launch remove --launcher URL --id <app id>

--launcher 是啟動器的區網位址；--file 是玩具抓得到的韌體下載網址（和啟動器的安裝核心同一個入口）。
"""
import argparse

import i18n

VERBS = ("list", "install", "switch", "remove")


def _t(key, **kw):
    return i18n.t(key, i18n.cli_lang(), **kw)


def add_parser(sub):
    p = sub.add_parser("launch", help=_t("cli.help.launch"))
    lsub = p.add_subparsers(dest="launch_cmd", required=True)

    def mk(name, help_key):
        q = lsub.add_parser(name, help=_t(help_key))
        q.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=_t("cli.help.json"))
        q.add_argument("--launcher", required=True, metavar="URL", help=_t("cli.help.launch.url"))
        return q

    mk("list", "cli.help.launch.list")
    q = mk("install", "cli.help.launch.install")
    q.add_argument("--file", required=True, metavar="URL", help=_t("cli.help.launch.file"))
    q.add_argument("--size", required=True, type=int, help=_t("cli.help.launch.size"))
    q.add_argument("--sha256", required=True, help=_t("cli.help.launch.sha256"))
    q.add_argument("--name", default=None, help=_t("cli.help.launch.name"))
    q.add_argument("--version", default=None, help=_t("cli.help.launch.version"))
    q.add_argument("--source", default=None, help=_t("cli.help.launch.source"))
    q = mk("switch", "cli.help.launch.switch")
    q.add_argument("--id", required=True, help=_t("cli.help.launch.id"))
    q = mk("remove", "cli.help.launch.remove")
    q.add_argument("--id", required=True, help=_t("cli.help.launch.id"))


async def _call(a, method, args, timeout=120.0):
    from cli import hubfile, mydevices
    from hub.client import RpcError
    path = a.hub_file if a.hub_file != str(hubfile.DEFAULT) else str(mydevices._state_dir(a) / "hub.json")
    c = await hubfile.tool_client(hubfile.read(path))
    try:
        try:
            return await c.rpc(c.hub_id, "launcher", method, args, timeout=timeout)
        except RpcError as e:
            if "no_such_capability" in str(e) or "no_such_method" in str(e):
                raise RuntimeError(_t("cli.launch.not_live")) from None
            raise
    finally:
        await c.close()


def _fail(rep, r):
    rep.say(_t("cli.launch.failed", code=r.get("code") or "error", message=r.get("message", "")))
    rep.data.update(code=r.get("code"))
    rep.ok = False
    return rep.finish()


def run(a, die, Report):
    import asyncio
    rep = Report("launch", getattr(a, "json", False))
    cmd, base = a.launch_cmd, {"launcher": a.launcher}
    if cmd == "list":
        r = asyncio.run(_call(a, "list", base))
        if not r.get("ok"):
            return _fail(rep, r)
        for app in r.get("apps") or []:
            mark = "*" if app.get("id") == r.get("active") else " "
            rep.say("%s %s %s %s (%s bytes)" % (mark, app.get("id"), app.get("name"),
                                                app.get("version") or "", app.get("size") or 0))
        rep.say(_t("cli.launch.free", free=r.get("free") or 0))
        rep.data.update(apps=r.get("apps"), active=r.get("active"), free=r.get("free"))
        return rep.finish()
    if cmd == "install":
        args = dict(base, file=a.file, size=a.size, sha256=a.sha256)
        for key in ("name", "version", "source"):
            if getattr(a, key, None):
                args[key] = getattr(a, key)
        r = asyncio.run(_call(a, "install", args, timeout=180.0))
        if not r.get("ok"):
            return _fail(rep, r)
        rep.say(_t("cli.launch.installed", id=r.get("id")))
        rep.data.update(id=r.get("id"))
        return rep.finish()
    args = dict(base, id=a.id)
    r = asyncio.run(_call(a, "switch" if cmd == "switch" else "remove", args,
                          timeout=180.0 if cmd == "switch" else 120.0))
    if not r.get("ok"):
        return _fail(rep, r)
    rep.say(_t("cli.launch.switched" if cmd == "switch" else "cli.launch.removed", id=a.id))
    if "free" in r:
        rep.data.update(free=r.get("free"))
    return rep.finish()
