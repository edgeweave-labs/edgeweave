"""weave show: show a scene file on a device's screen through the running Hub (display.scene.show).

A screen that draws only images (hub/hostrender.py: no font tiers, a max_image_bytes) gets the scene drawn on the host and sent as an image element;
`--host-render` forces that for any screen, `--no-host-render` sends the scene as it is. `--preview` saves what the screen will show (the host's drawing),
so a picture read back from the device can be compared with it.
"""
import asyncio

from cli.lang import T


def add_parser(sub):
    p = sub.add_parser("show", help=T("cli.show.help"))
    p.add_argument("node", metavar=T("cli.deploy.meta.device"))
    p.add_argument("scene", help=T("cli.show.scene"))
    p.add_argument("--cap", default=None, help=T("cli.help.shot.cap"))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--host-render", dest="host_render", action="store_const", const=True, default=None, help=T("cli.show.host_render"))
    mode.add_argument("--no-host-render", dest="host_render", action="store_const", const=False, help=T("cli.show.no_host_render"))
    p.add_argument("--preview", default=None, metavar="PNG", help=T("cli.show.preview"))
    return p


def _screen(c, ref, cap):
    n = c.find_node(ref)
    if n is None:
        names = T("cli.list_sep").join(x["name"] for x in c.directory["nodes"]) or T("cli.find.none")
        raise LookupError(T("cli.find.missing", ref=ref, names=names))
    scr = [x for x in n["caps"] if x["kind"] == "display.scene" and cap in (None, x["id"])]
    if not scr:
        raise LookupError(T("cli.shot.no_screen", name=n["name"], cap=T("cli.shot.id_cap", cap=cap) if cap else ""))
    if len(scr) > 1:
        raise LookupError(T("cli.shot.several", name=n["name"], ids=T("cli.list_sep").join(x["id"] for x in scr)))
    return n, scr[0]


def run(a, die, Report):
    import contract                               # not at import time: `weave --help` must not need the renderer or Pillow
    from cli import hubfile, imaging, scenefile
    from hub import hostrender
    rep = Report("show", a.json)

    async def go():
        c = await hubfile.tool_client(hubfile.read(a.hub_file))
        try:
            n, cap = _screen(c, a.node, a.cap)
            cdef = contract.load()["capabilities"]["display.scene"]
            spec = contract.checker().fields(cdef["spec"], cap["spec"], "spec")
            raw = scenefile.load(a.scene, spec["width"])
            scene = contract.checker().check("Scene", raw)
            host = hostrender.image_only(spec) if a.host_render is None else a.host_render
            fb = None
            if host:
                scene, fb = hostrender.to_images(spec, scene)
            r = await c.rpc(n["node_id"], cap["id"], "show", {"scene": scene}, timeout=30.0)
            return n, cap, spec, scene, host, fb, r
        finally:
            await c.close()
    try:
        n, cap, spec, scene, host, fb, r = asyncio.run(go())
    except hubfile.NoHub as e:
        return die(str(e), a.json, 1)
    except LookupError as e:
        return die(str(e), a.json, 1)
    except scenefile.SceneFileError as e:
        return die(T("cli.scene." + e.code, **e.params), a.json, 1)
    except hostrender.HostRenderError as e:
        return die(T("cli.show.err." + e.code, **e.params), a.json, 1)
    except ValueError as e:
        return die(T("cli.scene.contract_fail", err=e), a.json, 1)
    except Exception as e:  # noqa: BLE001        (RpcError: the device answered with an error, or the Hub refused)
        return die("%s: %s" % (type(e).__name__, e), a.json, 1)
    els = scene["elements"]
    rep.data.update(node=n["name"], cap=cap["id"], host_render=host, result=r,
                    images=[{k: v for k, v in el.items() if k != "bits"} | {"bytes": len(el["bits"])} for el in els if el["kind"] == "image"])
    if host and a.preview:
        imaging.save_png(a.preview, spec["width"], spec["height"], spec["palette"], fb)
        rep.data.update(preview=a.preview, sha256=imaging.sha256(fb))
        rep.say(T("cli.show.preview_saved", out=a.preview))
    if not (r or {}).get("ok"):                   # display.scene.show 的 result {ok, error?}
        rep.fail(T("cli.show.refused", name=n["name"], err=(r or {}).get("error")))
        return rep.finish()
    if host:
        size = sum(len(el["bits"]) for el in els)
        rep.say(T("cli.show.done_host", name=n["name"], n=len(els), bytes=size))
    else:
        rep.say(T("cli.show.done", name=n["name"]))
    return rep.finish()
