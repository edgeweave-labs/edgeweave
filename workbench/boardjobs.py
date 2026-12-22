"""The workbench's AI model generation: one background job at a time, progress that the page polls, and the result in the page's language.

The research itself is boardai/research.py (the same code as `weave board generate`). This module only keeps the jobs:
    jobs = BoardJobs()
    job = jobs.start(name, urls, uploads)          # raises research.ResearchError when the input is refused or one job already runs
    jobs.view(job, lang)                           # {job, status: running|done|failed, events: [{t, step, text}], docs, result}
    jobs.stop(job)
Jobs are kept in memory for an hour after they end; a restart of the workbench forgets them (the saved draft is a file, so nothing is lost).
"""
import asyncio
import time
import uuid

import i18n
from boardai import research
from cli import boards as board_cli
from hub import msg
from i18n import boardtext
from plugins import offers
from vibe import config as vconfig

KEEP_SECONDS = 3600


class Job:
    def __init__(self, jid, name, research_obj):
        self.id, self.name, self.research = jid, name, research_obj
        self.status, self.result, self.task = "running", None, None
        self.started, self.ended = time.time(), None
        self.events = []


class BoardJobs:
    def __init__(self, cfg=None, runner_factory=None, workroot="/var/tmp"):
        self.cfg = cfg
        self.runner_factory, self.workroot = runner_factory, workroot
        self.jobs = {}

    def _cfg(self):
        return self.cfg or vconfig.load()

    def available(self):
        return offers.offered("agent") and research.Research(self._cfg()).available()

    def running(self):
        return next((j for j in self.jobs.values() if j.status == "running"), None)

    def _gc(self):
        now = time.time()
        for jid in [k for k, j in self.jobs.items() if j.ended and now - j.ended > KEEP_SECONDS]:
            del self.jobs[jid]

    def start(self, name, urls, uploads, want_id=None):
        """Check the input, then run in the background. Returns the job id."""
        offers.need("agent")
        self._gc()
        cfg = self._cfg()
        if self.running() is not None:
            raise research.ResearchError("busy")
        lazy_name, urls, uploads = research.check_inputs(cfg, name, urls, uploads)        # refusals come back before anything starts
        r = research.Research(cfg, runner_factory=self.runner_factory, workroot=self.workroot)
        if not r.available():
            raise research.ResearchError("no_agent", command=(cfg["board_research"]["argv"] or cfg["agent"]["argv"])[0])
        job = Job(uuid.uuid4().hex[:12], lazy_name, r)
        r.on_event = job.events.append
        self.jobs[job.id] = job
        job.task = asyncio.ensure_future(self._run(job, name, urls, uploads, want_id))
        return job.id

    async def _run(self, job, name, urls, uploads, want_id):
        try:
            job.result = await job.research.run(name, urls, uploads, want_id=want_id)
            job.status = "done" if job.result["ok"] else ("stopped" if job.result.get("code") == "stopped" else "failed")
        except asyncio.CancelledError:
            job.result, job.status = {"ok": False, "code": "stopped", "params": {}, "problems": []}, "stopped"
        except Exception as e:  # noqa: BLE001  the page gets a plain failure, not a hung job
            job.result, job.status = {"ok": False, "code": "other", "params": {}, "problems": [], "detail": msg.internal(e)}, "failed"
        job.ended = time.time()

    def stop(self, jid):
        job = self.jobs.get(jid)
        if job is None:
            raise research.ResearchError("job_gone")
        if job.status == "running":
            job.research.stop()
        return job

    def view(self, jid, lang, since=0):
        job = self.jobs.get(jid)
        if job is None:
            raise research.ResearchError("job_gone")
        events = [dict(e, i=i, text=board_cli.step_text(e, lang)) for i, e in enumerate(job.events) if i >= since and e["step"] != "failed"]
        nar = getattr(job.research, "_nar", None)
        out = {"job": job.id, "status": job.status, "events": events, "next": len(job.events), "docs": len(nar.docs) if nar else 0,
               "elapsed": round((job.ended or time.time()) - job.started, 1)}
        if job.result is not None:
            out["result"] = result_view(job.result, lang)
        return out


def result_view(res, lang):
    """A research result as the page shows it: sentences in `lang`, nothing the page has to translate."""
    if not res.get("ok"):
        return {"ok": False, "code": res.get("code"), "error": board_cli.error_text(res, lang), "detail": res.get("detail"),
                "problems": boardtext.explain_all(res.get("problems") or [], lang), **offers.told({"kept_at": res.get("kept_at")}, "kept_at"), "docs": res.get("docs", [])}
    summary = i18n.t("board.gen.summary" if res["revision"] else "board.gen.summary_norev", lang, revision=res["revision"], sourced=res["sourced"],
                     fields=res["fields"], todo=res["todo_count"], conflicts=res["conflicts"])
    return {"ok": True, "id": res["id"], "status": res["status"], "name": res.get("name"), "todo_count": res["todo_count"], "revision": res["revision"],
            "revision_uncertain": res["revision_uncertain"], "conflicts": res["conflicts"], "fields": res["fields"], "sourced": res["sourced"],
            "render": dict(res["render"], text=board_cli.render_text(res["render"], lang)), "summary": summary, "docs": res.get("docs", []),
            "cost_usd": res.get("cost_usd"), "seconds": res.get("seconds")}
