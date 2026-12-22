"""Model research: an external agent reads a board's documents and writes a draft model; the program checks it and saves it.

    r = Research(cfg=vconfig.load(), on_event=print)
    result = await r.run("Acme Board", urls=["https://..."], uploads=[("sch.pdf", b"...")])

The agent is the one of config/vibe.toml ([agent] argv, model by [board_research]); this module adds the part that is specific here:
a work folder with the format reference, the one output file, permissions narrowed to "read the web and the work folder, write the one
file" (boardai/guard.py), a plain progress feed (events with a `step` code; each surface writes them in its own language),
the checks of boardai/post.py, and the save as a draft into my models (plugins/library.import_text, which uses contract/boardlib; the folder is the `boards_dir` setting).

Events: {"t": seconds, "step": start|read|search|write|check|fix|save|done|failed|blocked, ...params}. `read` has `what` (url|file) and `target`.
Result: {"ok", "id", "path", "status", "todo", "todo_count", "revision", "revision_uncertain", "conflicts", "render", "docs",
         "cost_usd", "seconds", "added_todo"} or {"ok": False, "code", "params", "problems" (raw: i18n/boardtext.explain_all(problems, lang) makes the sentences), "docs", "kept_at"}.
"""
import asyncio
import ipaddress
import json
import os
import re
import shutil
import tempfile
import time
import urllib.parse
from pathlib import Path

import plugins
from boardai import post, prefetch, prompt
from contract import boardlib, boardprofile as bp
from hub import msg
from i18n import boardtext
from plugins import library
from vibe import agent as vagent
from vibe import config as vconfig

ROOT = Path(__file__).resolve().parent.parent
from sdk_path import SDK_ROOT  # noqa: E402
GUARD = ROOT / "boardai" / "guard.py"
UPLOAD_EXT = {".pdf", ".txt", ".md", ".html", ".htm", ".json", ".csv", ".toml", ".png", ".jpg", ".jpeg", ".webp"}
OUT_NAME = "draft.toml"


class ResearchError(Exception):
    """A refusal with a stable `code` (catalog key board.gen.err.<code>) and the `params` of its sentence."""

    def __init__(self, code, **params):
        super().__init__(code)
        self.code, self.params = code, params


def slug(name):
    s = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return s[:48].strip("-") or "model"


def free_id(base):
    """`base`, or `base-2`, `base-3`... : an id that no model of any folder uses."""
    taken = {e["id"] for e in library.list_models()}
    if base not in taken:
        return base
    n = 2
    while "%s-%d" % (base, n) in taken:
        n += 1
    return "%s-%d" % (base, n)


def check_inputs(cfg, name, urls, uploads):
    """Clean the user's input; raise ResearchError with a plain code. Returns (name, urls, uploads)."""
    br = cfg["board_research"]
    name = " ".join(str(name or "").split())
    urls = [u.strip() for u in (urls or []) if str(u).strip()]
    uploads = list(uploads or [])
    if not name and urls:
        name = urls[0]                                         # lazy mode: the link is enough; the agent names the board
    if not name or (not urls and not uploads):
        raise ResearchError("no_input")
    if len(name) > 200:
        raise ResearchError("bad_name")
    if len(urls) > br["max_urls"]:
        raise ResearchError("too_many_urls", max=br["max_urls"])
    for u in urls:
        try:
            p = urllib.parse.urlsplit(u)
            host = p.hostname or ""
        except ValueError:
            raise ResearchError("bad_url", url=u) from None
        if p.scheme not in ("http", "https") or not host:
            raise ResearchError("bad_url", url=u)
        try:
            internal = ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
        except ValueError:
            internal = host == "localhost" or host.endswith(".localhost")
        if internal:
            raise ResearchError("url_internal", url=u)
    if len(uploads) > br["max_uploads"]:
        raise ResearchError("too_many_files", max=br["max_uploads"])
    clean, seen = [], set()
    for fname, data in uploads:
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(str(fname))).strip("._") or "file"
        if Path(base).suffix.lower() not in UPLOAD_EXT:
            raise ResearchError("bad_file_type", name=base)
        if len(data) > br["max_upload_mb"] * 1024 * 1024:
            raise ResearchError("file_too_big", name=base, mb=br["max_upload_mb"])
        while base in seen:
            base = "_" + base
        seen.add(base)
        clean.append((base, data))
    return name, urls, clean


def build_command(cfg, work, out, code_root, prompt_text, model=None, session=None, resume=False):
    """(argv, stdin text or None). The agent's command is [agent].argv with this task's tools, system prompt and narrowed permissions."""
    a, br = cfg["agent"], cfg["board_research"]
    argv_t = br["argv"] or a["argv"]
    work, out = str(Path(work).resolve()), str(Path(out).resolve())
    guard = "%s %s" % (vagent.PY, GUARD)
    settings = {"permissions": {"allow": ["Read", "Glob", "Grep"], "deny": ["Task", "Agent", "Bash", "NotebookEdit"]},
                "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": guard, "timeout": 20}]}]}}
    sub = {"{tools}": ",".join(br["tools"]), "{model}": model or br["model"], "{effort}": br["effort"],
           "{system}": prompt.SYSTEM.replace("{out}", os.path.relpath(out, work)), "{root}": work,
           "{settings}": json.dumps(settings, ensure_ascii=False), "{max_budget}": str(br["max_budget_usd"]), "{session}": session or ""}

    def expand(items):
        res = []
        for it in items:
            for k, v in sub.items():
                it = it.replace(k, v)
            res.append(it)
        return res
    argv = expand(argv_t)
    if session:
        argv += expand(a["resume_argv"] if resume else a["new_session_argv"])
    if a["prompt_via"] == "arg":
        return argv + [prompt_text], None
    return argv, prompt_text


class Narrator:
    """The agent's stream (Claude Code stream-json) -> progress events. Only what a person wants to see: which document is being read."""

    def __init__(self, work, emit, aliases=None):
        self.work, self.emit = str(work), emit
        self.aliases = dict(aliases or {})        # a PDF the program downloaded: file name -> the address it came from (that is what people see)
        self.docs = []                 # urls and file names read so far, in order, no repeats

    def _doc(self, what, target):
        if target and target not in self.docs:
            self.docs.append(target)
        self.emit({"step": "read", "what": what, "target": target, "n": len(self.docs)})

    def feed(self, msg):
        t = msg.get("type")
        if t == "assistant":
            for blk in (msg.get("message") or {}).get("content") or []:
                if blk.get("type") != "tool_use":
                    continue
                name, inp = blk.get("name"), blk.get("input") or {}
                if name == "WebFetch":
                    self._doc("url", str(inp.get("url") or ""))
                elif name == "WebSearch":
                    self.emit({"step": "search", "query": str(inp.get("query") or "")[:120]})
                elif name == "Read":
                    p = str(inp.get("file_path") or "")
                    if "/uploads/" in p or p.startswith("uploads/"):
                        fname = os.path.basename(p)
                        self._doc("url", self.aliases[fname]) if fname in self.aliases else self._doc("file", fname)
                elif name in ("Write", "Edit", "MultiEdit"):
                    self.emit({"step": "write"})
        elif t == "user":
            for blk in (msg.get("message") or {}).get("content") or []:
                if isinstance(blk, dict) and blk.get("type") == "tool_result" and blk.get("is_error"):
                    c = blk.get("content")
                    text = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
                    if "board research guard" in text:
                        self.emit({"step": "blocked", "detail": text[:200]})


class Research:
    def __init__(self, cfg=None, on_event=None, runner_factory=None, workroot="/var/tmp", code_root=ROOT, keep_work=False, prefetch_fn=None):
        self.cfg = cfg or vconfig.load()
        self.on_event = on_event
        self.runner_factory = runner_factory or vagent.Runner
        self.workroot, self.code_root, self.keep_work = workroot, code_root, keep_work
        self.prefetch_fn = prefetch_fn or prefetch.prefetch
        self.events, self.runner, self.stopped = [], None, False
        self.t0 = time.monotonic()
        self.work = None

    def emit(self, ev):
        ev = dict(ev, t=round(time.monotonic() - self.t0, 1))
        self.events.append(ev)
        if self.on_event:
            try:
                self.on_event(ev)
            except Exception:  # noqa: BLE001  a display problem must not stop the research
                pass

    def stop(self):
        self.stopped = True
        if self.runner is not None:
            self.runner.stop()

    def available(self):
        argv = self.cfg["board_research"]["argv"] or self.cfg["agent"]["argv"]
        return shutil.which(argv[0]) is not None

    # ------------------------------------------------------------------ work folder

    def _prepare(self, uploads):
        self.work = Path(tempfile.mkdtemp(prefix="ew-boardai-", dir=self.workroot))
        (self.work / "ref").mkdir()
        (self.work / "uploads").mkdir()
        (self.work / "out").mkdir()
        ref = SDK_ROOT / "docs" / "reference" / "board-profile.md"          # the board profile format and its schema are the SDK's
        shutil.copy(ref, self.work / "ref" / "board-profile.md")
        shutil.copy(SDK_ROOT / "contract" / "board-profile.schema.json", self.work / "ref" / "board-profile.schema.json")
        (self.work / "ref" / "capability-kinds.md").write_text(prompt.capability_kinds_text(), encoding="utf-8")
        (self.work / "ref" / "example.toml").write_text(prompt.EXAMPLE, encoding="utf-8")
        for fname, data in uploads:
            (self.work / "uploads" / fname).write_bytes(data)
        return self.work / "out" / OUT_NAME

    @staticmethod
    def _task(name, urls, uploads, fetched=()):
        lines = ["Board to describe: %s" % name, ""]
        if urls:
            lines.append("Start from these links (then follow links to the same product's documents):")
            lines += ["- %s" % u for u in urls]
        if uploads:
            lines.append("Files the user gave you (read them with Read):")
            lines += ["- uploads/%s" % f for f, _ in uploads]
        if fetched:
            lines.append("PDFs the program downloaded from those pages (read them with Read; cite the address as the source):")
            lines += ["- uploads/%s  (from %s)" % (f, u) for f, u, _ in fetched]
        lines += ["", "Write the draft to out/%s following your rules, then give the short summary." % OUT_NAME]
        return "\n".join(lines)

    async def _call(self, prompt_text, out, session=None, resume=False):
        br = self.cfg["board_research"]
        argv, stdin = build_command(self.cfg, self.work, out, self.code_root, prompt_text, session=session, resume=resume)
        env = vagent.build_env(self.cfg, EW_BOARD_WORK=self.work, EW_BOARD_OUT=out)
        nar = self._nar
        self.runner = self.runner_factory()
        return await self.runner.run(argv, stdin, env, self.work, nar.feed, br["timeout_seconds"], br["max_turns"],
                                     raw_path=self.work / "agent-stream.jsonl")

    # ------------------------------------------------------------------ the whole run

    async def run(self, name, urls=(), uploads=(), want_id=None):
        try:
            return await self._run(name, urls, uploads, want_id)
        except ResearchError as e:
            return self._failed(e.code, e.params)
        except boardlib.LibraryError as e:              # the file could not be edited or saved the safe way
            return self._failed("invalid", {}, problems=e.problems or [bp.problem("", "unsafe_edit", detail=e.code)])
        except Exception as e:  # noqa: BLE001  the page and the command line get a plain failure, never a traceback
            return self._failed("internal", {"no": msg.noted(e)})
        finally:
            if self.work is not None and not self.keep_work:
                shutil.rmtree(self.work, ignore_errors=True)

    async def _run(self, name, urls, uploads, want_id):
        cfg = self.cfg
        lazy = not " ".join(str(name or "").split())
        name, urls, uploads = check_inputs(cfg, name, urls, uploads)
        if not self.available():
            raise ResearchError("no_agent", command=(cfg["board_research"]["argv"] or cfg["agent"]["argv"])[0])
        out = self._prepare(uploads)
        self._nar = Narrator(self.work, self.emit)
        self.emit({"step": "start", "name": name, "urls": len(urls), "files": len(uploads)})
        br = cfg["board_research"]
        fetched = []
        if urls and br["max_prefetch"] > 0:
            fetched = await asyncio.to_thread(self.prefetch_fn, urls, br["max_prefetch"], br["max_upload_mb"] * 1024 * 1024)
            for fname, _, data in fetched:
                (self.work / "uploads" / fname).write_bytes(data)
            if fetched:
                self.emit({"step": "prefetch", "n": len(fetched)})
            if self.stopped:                      # there was no agent to stop yet
                raise ResearchError("stopped")
        self._nar.aliases = {f: u for f, u, _ in fetched}
        session = vagent.new_session()
        res = await self._call(self._task(name, urls, uploads, fetched), out, session=session)
        cost = res.cost_usd or 0.0
        self._agent_failed(res)
        model_id = want_id
        for attempt in range(cfg["board_research"]["max_fix_attempts"] + 1):
            if not out.exists() or not out.read_text(encoding="utf-8", errors="replace").strip():
                raise ResearchError("no_output", summary=(res.text or "")[:300])
            self.emit({"step": "check"})
            raw = out.read_text(encoding="utf-8", errors="replace")
            if model_id is None:                      # the id follows the name the user typed, or the agent's name when only a link was given
                named = (bp.parse_toml(raw)[0] or {}).get("name") if lazy else None
                model_id = free_id(slug(named if isinstance(named, str) and named else name))
            text, rep = post.finalize(raw, model_id, None if lazy else name)
            problems = rep["problems"]
            if not problems:
                break
            if attempt >= cfg["board_research"]["max_fix_attempts"] or not res.session_id:
                return self._invalid(text, model_id, problems, cost)
            self.emit({"step": "fix", "n": len(problems)})
            res = await self._call(self._fix_prompt(problems, out), out, session=res.session_id, resume=True)
            cost += res.cost_usd or 0.0
            self._agent_failed(res)
        data, _ = bp.parse_toml(text)
        render = post.render_check(data)
        self.emit({"step": "save"})
        saved = library.import_text(text, model_id)
        result = {"ok": True, "id": saved["id"], "path": saved["path"], "status": "draft", "name": rep["name"], "todo": rep["todo"],
                  "todo_count": len(rep["todo"]), "added_todo": rep["added_todo"], "revision": rep["revision"],
                  "revision_uncertain": rep["revision_uncertain"], "conflicts": rep["conflicts"], "fields": rep["fields"],
                  "sourced": rep["sourced"], "render": render, "docs": list(self._nar.docs), "cost_usd": round(cost, 4),
                  "seconds": round(time.monotonic() - self.t0, 1), "work": str(self.work) if self.keep_work else None}
        self.emit({"step": "done", "id": saved["id"], "todo": len(rep["todo"])})
        return result

    def _failed(self, code, params, problems=(), detail=None):
        self.emit({"step": "failed", "code": code})
        out = {"ok": False, "code": code, "params": params, "problems": list(problems), "docs": list(getattr(getattr(self, "_nar", None), "docs", [])),
               "seconds": round(time.monotonic() - self.t0, 1)}
        if detail:
            out["detail"] = detail
        return out

    def _agent_failed(self, res):
        if res.ok:
            return
        if res.killed == "stopped" or self.stopped:
            raise ResearchError("stopped")
        if res.killed == "timeout":
            raise ResearchError("timeout", seconds=self.cfg["board_research"]["timeout_seconds"])
        if res.killed == "max_turns":
            raise ResearchError("too_long", turns=self.cfg["board_research"]["max_turns"])
        raise ResearchError("agent_failed", detail=(res.raw_error or res.error or "")[:300])

    @staticmethod
    def _fix_prompt(problems, out):
        lines = ["The program checked out/%s and found problems. Fix them with Edit (or rewrite the file), keeping every source and todo entry that is still true:" % OUT_NAME]
        lines += ["- %s: %s" % (x["path"] or "(whole file)", x["reason"]) for x in boardtext.explain_all(problems, "en")]
        return "\n".join(lines)

    def _invalid(self, text, model_id, problems, cost):
        d = plugins.boards_dir() / ".failed"            # not listed by the library (it reads *.toml of the folder itself)
        d.mkdir(parents=True, exist_ok=True)
        kept = d / (model_id + ".toml")
        kept.write_text(text, encoding="utf-8")
        self.emit({"step": "failed", "code": "invalid"})
        return {"ok": False, "code": "invalid", "params": {}, "problems": problems, "docs": list(self._nar.docs),
                "kept_at": str(kept), "cost_usd": round(cost, 4), "seconds": round(time.monotonic() - self.t0, 1)}
