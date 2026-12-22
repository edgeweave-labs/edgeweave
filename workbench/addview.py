"""The workbench's "Add a device" guide: what /api/add/... says. The steps themselves are cli/adddevice.py (the same code as `weave device add`).

    GET  /api/add/options?model=<id>    {model, live, usb: {supported, key}, pending: [devices the Hub sees but nobody added]}
    POST /api/add/sim      {model, name?}                   -> {ok, node}            a simulated device in this workbench
    POST /api/add/pair     {name}                           -> {ok, node, key, listening, hub_host, hub_port}   a key for a network device
    POST /api/add/unpair   {name}                           -> {ok, withdrawn}       take back a key nobody used (the guide was left); withdrawn is false
                                                             when the device has connected already (its key stays) or there is no such key
    POST /api/add/usb      {model, name, ssid, password}    -> {ok, job}             key + secrets file + build + backup + write
    POST /api/add/check    {node, model?}                   -> {ok, job}             online, test screen read back, a button press
    GET  /api/add/job/<id>?since=N      {job, status: running|done|failed, events: [{step, text}], next, result?}
    GET  /api/add/job/<id>/screen.png   the test screen as the device sent it back
    POST /api/add/finish   {node, label?}                   -> {ok, device}          register: it is one of my devices now

Writing to a device happens only in the `usb` job, through the flasher (`wb.flasher`, default cli.adddevice.CliFlasher): a backup of the factory
firmware first, as the `weave device flash` command demands. A refusal is {ok: false, code, error} with a sentence in the page's language that
says what happened and what to do next (catalog dev.add.err.*). One job at a time.
"""
import asyncio
import time
import uuid

import i18n
from cli import adddevice as ad
from contract import boardlib
from plugins import library
from workbench.httpd import HttpError, Response, json_response

DEFAULT_TIMEOUTS = {"online_s": 120.0, "show_s": 90.0, "button_s": 120.0}
KEEP_SECONDS = 3600


class Job:
    def __init__(self, kind, node):
        self.id, self.kind, self.node = uuid.uuid4().hex[:12], kind, node
        self.status, self.result, self.error, self.png = "running", None, None, None
        self.events, self.ended = [], None


def refuse(e, lang, status=409):
    return json_response({"ok": False, "code": e.code, "error": ad.sentence(e, lang), "params": e.params}, 400 if e.code in ("bad_request", "bad_node_name") else status)


def mount(wb, get, post):
    jobs = {}

    def running():
        return next((j for j in jobs.values() if j.status == "running"), None)

    def gc():
        for k in [k for k, j in jobs.items() if j.ended and time.time() - j.ended > KEEP_SECONDS]:
            del jobs[k]

    def hub():
        if wb.client is None:
            raise ad.AddError("not_live")
        return ad.HubCalls(wb.client)

    def need_live():
        if not wb.devices.enabled:
            raise ad.AddError("not_live")

    def flasher():
        if getattr(wb, "flasher", None) is None:
            wb.flasher = ad.CliFlasher()
        return wb.flasher

    def timeouts():
        return {**DEFAULT_TIMEOUTS, **(getattr(wb, "add_timeouts", None) or {})}

    def start(kind, node, work):
        """Run `work(emit)` in the background as a job; its AddError becomes the job's error."""
        gc()
        if running() is not None:
            raise ad.AddError("busy")
        job = Job(kind, node)
        jobs[job.id] = job

        async def run():
            try:
                job.result = await work(job.events.append)
                job.status = "done"
            except ad.AddError as e:
                job.error, job.status = e, "failed"
            except asyncio.CancelledError:
                job.error, job.status = ad.AddError("other"), "failed"
                raise
            except Exception as e:  # noqa: BLE001  a plain failure for the page, not a hung job
                job.error, job.status = ad.AddError("other", detail="%s: %s" % (type(e).__name__, e)), "failed"
            finally:
                job.ended = time.time()
        wb._spawn(run())
        return job

    def body(req):
        a = req.json()
        if not isinstance(a, dict):
            raise ad.AddError("bad_request")
        return a

    def text_arg(a, key, required=True):
        v = a.get(key)
        if v is None and not required:
            return ""
        if not isinstance(v, str) or (required and not v.strip()):
            raise ad.AddError("bad_request")
        return v.strip()

    # ------------------------------------------------------------ what the guide offers

    @get("/api/add/options")
    async def options(req):
        model_id = req.arg("model", "")
        info = {"live": wb.devices.enabled, "usb": ad.usb_support(model_id) if model_id else {"supported": False, "key": None},
                "pending": [{"name": d["name"], "board": d["board"], "label": d["label"]} for d in (wb.devices.devices if wb.devices.enabled else []) if not d["added"] and "refused" not in d["why_not"]]}
        if model_id:
            try:
                e = library.find_model(model_id)[0]
                info["model"] = {"id": e["id"], "name": e["name"], "screen": e["screen"], "status": e["status"], "todo_count": e["todo_count"]}
            except boardlib.LibraryError:
                return refuse(ad.AddError("no_such_model", model=model_id), req.lang)
        return json_response(info)

    # ------------------------------------------------------------ step 2: connect

    @post("/api/add/sim")
    async def add_sim(req):
        try:
            a = body(req)
            model = text_arg(a, "model")
            ad.model_data(model)
            from workbench.core import WorkbenchError
            try:
                node = await wb.add_sim(model, a.get("name") or None)
            except WorkbenchError as e:
                raise HttpError(e.status, str(e), **e.params) from None
        except ad.AddError as e:
            return refuse(e, req.lang)
        return json_response({"ok": True, "node": node})

    @post("/api/add/pair")
    async def pair(req):
        try:
            need_live()
            a = body(req)
            r = await ad.pair(hub(), text_arg(a, "name"))
        except ad.AddError as e:
            return refuse(e, req.lang)
        return json_response({"ok": True, **{k: r.get(k) for k in ("node", "key", "node_id", "listening", "hub_host", "hub_port")}})

    @post("/api/add/unpair")
    async def unpair(req):
        try:
            need_live()
            r = await hub().call("devices", "unpair", node=text_arg(body(req), "name"))
        except ad.AddError as e:
            return refuse(e, req.lang)
        return json_response({"ok": True, "withdrawn": bool(r.get("ok"))})

    @post("/api/add/usb")
    async def usb(req):
        try:
            need_live()
            a = body(req)
            model, name = text_arg(a, "model"), text_arg(a, "name")
            ssid, password = text_arg(a, "ssid", False), str(a.get("password") or "")

            async def work(emit):
                h = hub()
                emit({"step": "pair", "name": name})
                prep = await ad.prepare_usb(h, model, name, ssid, password)
                fl = flasher()
                try:
                    return await asyncio.to_thread(ad.run_usb, fl, prep["key"], prep["env"], None, emit)
                except ad.AddError:
                    raise
            job = start("usb", name, work)
        except ad.AddError as e:
            return refuse(e, req.lang)
        return json_response({"ok": True, "job": job.id})

    # ------------------------------------------------------------ step 3: check, then register

    @post("/api/add/check")
    async def check(req):
        try:
            a = body(req)
            node = text_arg(a, "node")
            model = text_arg(a, "model", False) or None
            t = timeouts()

            async def work(emit):
                res = await ad.check_device(wb.client, node, emit, expect_board=model, **t)
                job.png = (res.get("screen") or {}).get("png")
                if res.get("screen"):
                    res["screen"] = {k: v for k, v in res["screen"].items() if k != "png"}
                return res
            job = start("check", node, work)
        except ad.AddError as e:
            return refuse(e, req.lang)
        return json_response({"ok": True, "job": job.id})

    @get(r"/api/add/job/([0-9a-f]+)")
    async def job_view(req, jid):
        job = jobs.get(jid)
        if job is None:
            return refuse(ad.AddError("job_gone"), req.lang, 404)
        since = int(req.arg("since", "0") or 0)
        out = {"job": job.id, "kind": job.kind, "status": job.status, "next": len(job.events),
               "events": [dict(e, i=i, text=ad.progress_text(e, req.lang)) for i, e in enumerate(job.events) if i >= since]}
        if job.status == "done":
            out["result"] = {"ok": True, **(job.result or {}), "has_png": job.png is not None}
        elif job.status == "failed":
            out["result"] = {"ok": False, "code": job.error.code, "error": ad.sentence(job.error, req.lang), "params": {k: v for k, v in job.error.params.items() if k != "detail"}}
        return json_response(out)

    @get(r"/api/add/job/([0-9a-f]+)/screen\.png")
    async def job_png(req, jid):
        job = jobs.get(jid)
        if job is None or not job.png:
            raise HttpError(404, "srv.no_screen_yet")
        return Response(job.png, 200, "image/png")

    @post("/api/add/finish")
    async def finish(req):
        try:
            a = body(req)
            dev = await ad.finish(hub(), text_arg(a, "node"), text_arg(a, "label", False) or None)
        except ad.AddError as e:
            return refuse(e, req.lang)
        wb.devices.poke()
        return json_response({"ok": True, "device": dev, "message": i18n.t("dev.add.check.added", req.lang, name=dev["label"] or dev["name"])})
