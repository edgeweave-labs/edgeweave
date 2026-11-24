"""weave app install|remove|rollback|on: apps that live on a device (SD card or internal storage), pushed by the live Hub (hub/appinstall.py, contract hub.apps).

These are not `weave deploy`: that one runs an app on the Hub and drives a device from there; these put the app on the device itself, where it runs without the Hub.
The Hub does the work (it picks the version out of its app sources, packs it and pushes it); this is only the command line in front of it, the same requests the store app on the device sends.
"""
import asyncio

from cli.lang import T


async def _call(a, method, args, timeout=120.0):
    from cli import hubfile, mydevices
    from hub.client import RpcError
    path = a.hub_file if a.hub_file != str(hubfile.DEFAULT) else str(mydevices._state_dir(a) / "hub.json")
    c = await hubfile.tool_client(hubfile.read(path))
    try:
        try:
            return await c.rpc(c.hub_id, "apps", method, args, timeout=timeout)
        except RpcError as e:
            if "no_such_capability" in str(e) or "no_such_method" in str(e):
                raise RuntimeError(T("cli.appdev.not_live")) from None
            raise
    finally:
        await c.close()


def _perms(items):
    out = {}
    for it in items or []:
        k, _, v = it.partition("=")
        if not v:
            raise ValueError(T("cli.appdev.bad_perm", item=it))
        out[k] = v
    return out


def _fail(rep, r):
    rep.say(T("cli.appdev.failed", code=r.get("code") or "error", message=r.get("message", "")))
    for x in r.get("reasons") or []:
        rep.say("  - " + x)
    if r.get("needs_confirm"):
        rep.say(T("cli.appdev.needs_confirm", classes=", ".join(r["needs_confirm"])))
    rep.data.update(code=r.get("code"), reasons=r.get("reasons"))
    rep.ok = False
    return rep.finish()


def run(a, die, Report):
    from cli import hubfile
    as_json = getattr(a, "json", False)
    try:
        return asyncio.run(_run(a, Report, as_json))
    except (hubfile.NoHub, ConnectionError, OSError, FileNotFoundError, RuntimeError, asyncio.TimeoutError, ValueError) as e:
        return die(str(e) or e.__class__.__name__, as_json, 1)


async def _run(a, Report, as_json):
    rep = Report("app " + a.app_cmd, as_json)
    if a.app_cmd == "on":
        r = await _call(a, "installed", {"node": a.device})
        if not r.get("ok"):
            return _fail(rep, r)
        rep.say(T("cli.appdev.on", device=a.device, n=len(r["apps"]), state=T("cli.appdev.stale") if r.get("stale") else ""))
        for x in r["apps"]:
            rep.say(T("cli.appdev.line", id=x["id"], version=x["version"] or "-", store=x["store"], source=x["source"], prev=T("cli.appdev.has_prev") if x.get("prev") else ""))
        rep.data.update(apps=r["apps"], online=r["online"], stale=r["stale"])
        return rep.finish()
    if a.app_cmd == "install":
        args = {"node": a.device, "app": a.app, "target": a.target}
        if a.version:
            args["version"] = a.version
        if a.perm:
            args["permissions"] = _perms(a.perm)
        if a.confirm:
            args["confirm"] = a.confirm
        r = await _call(a, "install", args)
        if not r.get("ok"):
            return _fail(rep, r)
        i = r["installed"]
        rep.say(T("cli.appdev.installed", app=a.app, device=a.device, version=i["version"] or i["short"], store=i["store"]))
        if i.get("fallback"):
            rep.say(T("cli.appdev.fallback"))
        rep.data.update(installed=i)
        return rep.finish()
    r = await _call(a, a.app_cmd, {"node": a.device, "app": a.app})
    if not r.get("ok"):
        return _fail(rep, r)
    if a.app_cmd == "remove":
        rep.say(T("cli.appdev.removed", app=a.app, device=a.device))
    else:
        i = r["installed"]
        rep.say(T("cli.appdev.rolled_back", app=a.app, device=a.device, version=i["version"] or i["short"]))
        rep.data.update(installed=i)
    return rep.finish()
