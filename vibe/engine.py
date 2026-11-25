"""vibe 迴圈的引擎：一句話 →（設計確認）→ agent 寫 → 模擬場讀回畫面驗證 →（自動修正）→ 版本。

一個小專案同一時間只跑一輪，後來的話排隊；全站同時進行的輪數有上限。每一輪：
  1. 開這個小專案自己的模擬場（Field）；2. 叫 agent（外部指令，config/vibe.toml）；3. 檢查有沒有越界的變動（越界的還原、這一輪失敗）；
  4. 工作台自己從模擬節點讀回畫面判斷成不成功（不採信 agent）；沒成功就把問題交回 agent 再修（次數有上限）；
  5. 做成一個版本（git commit，在這個小專案自己的 repo 裡）。
"""
import asyncio
import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path

from cli import scaffold
from hub.apphost import AppError, load_app
from vibe import agent as agent_mod
from vibe import check as check_mod
from vibe import events, sims, store
from vibe.config import ROOT as CODE_ROOT
from vibe.config import load as load_config
from vibe.field import Field

def tree_digest(app_dir):
    """小專案資料夾底下會影響執行的檔案（app.toml、main.lua…；不含設計稿、說明、.vibe）的內容指紋：用來知道 agent 這一輪有沒有真的改東西。"""
    import hashlib
    h = hashlib.sha1()
    base = Path(app_dir)
    for f in sorted(base.rglob("*")):
        rel = f.relative_to(base)
        if rel.parts[0] in (".vibe", ".git", "design", "shots") or rel.name == "SPEC.md" or not f.is_file():
            continue                      # 設計稿、說明、縮圖不算「改了小專案」
        h.update(str(rel).encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


PREV_RE = re.compile(r"^\s*(回到上一版|上一版|回上一版|undo)\s*[。.!！]?\s*$", re.I)
VER_RE = re.compile(r"^\s*回到第\s*(\d+)\s*版\s*[。.!！]?\s*$")
SLUG_RE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+){0,3}")


class EngineError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Proj:
    def __init__(self, name, st):
        self.name, self.store = name, st
        self.queue = []
        self.worker = None
        self.runner = None
        self.status = "idle"
        self.round_t0 = None


class Engine:
    def __init__(self, root, cfg=None, code_root=None, broadcast=None, check_timeout=None):
        self.root = Path(root).resolve()
        self.code_root = Path(code_root).resolve() if code_root else CODE_ROOT
        self.cfg = cfg or load_config()
        self.broadcast = broadcast or (lambda ev: None)
        self.check_timeout = check_timeout or self.cfg["limits"]["check_timeout_seconds"]
        self.device_boards = lambda: []       # the model ids of the registered physical devices (the workbench sets it; the default simulators start from these)
        self.projects = {}
        self.fields = {}
        self._sem = None
        self._janitor = None
        self._closed = False

    # ------------------------------------------------------------------ 對外：查

    def app_names(self):
        d = self.root
        return sorted(p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith(".") and (p / "app.toml").exists()) if d.is_dir() else []

    def proj(self, name, create=False):
        p = self.projects.get(name)
        if p is None:
            if not store.NAME_RE.match(name or ""):
                raise EngineError("小專案名稱不合法", 400)
            st = store.Store(self.root, name)
            if not st.exists():
                raise EngineError("沒有這個小專案：%s" % name, 404)
            p = self.projects[name] = Proj(name, st)
            st_status = st.meta.get("status")
            p.status = "stopped" if st_status in ("running", "queued") else (st_status or "idle")
        return p

    def summary(self, name):
        p = self.proj(name)
        m = p.store.meta
        last = p.store.versions[-1] if p.store.versions else None
        thumbs = [{"node": t["node"], "url": self._file_url(name, t["file"])} for t in (last or {}).get("thumbs", [])
                  if (p.store.dir / t["file"]).is_file()]               # 檔案被人手動清掉了就不顯示破圖
        return {"name": name, "title": m.get("title") or name, "status": p.status, "queued": len(p.queue),
                "round": m.get("rounds", 0),                            # 已經開始的最新一輪（排隊中的話是第幾輪，見 say 回的 round）
                "sentence": m.get("sentence"), "updated": m.get("updated"),
                "touched": p.store.touched, "versions": len(p.store.versions), "thumbs": thumbs,
                "summary": self._app_summary(name), "needs": len(p.store.needs())}

    def _app_summary(self, name):
        try:
            import tomllib
            s = str(tomllib.loads((self.root / name / "app.toml").read_text(encoding="utf-8")).get("summary", ""))
        except (OSError, ValueError):
            return ""
        return "" if s.startswith("一句白話") else s            # 範本裡的提示文字不算說明

    def list_summaries(self):
        items = [self.summary(n) for n in self.app_names()]
        items.sort(key=lambda s: (-(s["updated"] or 0), s["name"]))
        return items

    def needs_all(self):
        out = []
        for n in self.app_names():
            out += store.Store(self.root, n).needs()
        return sorted(out, key=lambda x: -x["t"])

    @staticmethod
    def _file_url(name, rel):
        return "/api/vibe/p/%s/file/%s" % (name, rel)

    def detail(self, name):
        p = self.proj(name)
        chat = [self._public_entry(name, e) for e in p.store.chat]
        return {"summary": self.summary(name), "chat": chat, "versions": [self._public_version(name, v) for v in p.store.versions],
                "sims_text": self.sims_text(name), "limits": self.cfg["limits"]}

    def _public_version(self, name, v):
        v = dict(v)
        v["thumbs"] = [{"node": t["node"], "url": self._file_url(name, t["file"]), "width": t.get("width"),
                        "height": t.get("height"), "refresh": t.get("refresh")} for t in v.get("thumbs", [])
                       if (self.root / name / ".vibe" / t["file"]).is_file()]
        return v

    def _public_entry(self, name, e):
        e = dict(e)
        if e["kind"] == "designs":
            e["options"] = [dict(o, imgs=[dict(m, url=self._file_url(name, m["file"])) for m in o.get("imgs", [])]) for o in e.get("options", [])]
        elif e["kind"] == "version":
            e["thumbs"] = [{"node": t["node"], "url": self._file_url(name, t["file"]), "width": t.get("width"),
                            "height": t.get("height"), "refresh": t.get("refresh")} for t in e.get("thumbs", [])]
        return e

    # ------------------------------------------------------------------ 模擬器（這個小專案在哪些型號上跑；規則在 vibe/sims.py）

    def spec_of(self, name):
        """The app's `app.toml` as the planner reads it (the working copy), or None when it cannot be read right now (an agent may be mid-edit)."""
        try:
            return load_app(self.root / name)
        except (AppError, OSError):
            return None

    def sims_of(self, name):
        """The model ids this app is simulated on. First time (a new app, or one made before the choice existed): the default, which is kept."""
        st = self.proj(name).store
        if st.sims is not None:
            return st.sims
        spec = self.spec_of(name)
        if spec is None:
            return []
        ids = sims.defaults(spec, sims.models(), self.device_boards(), sims.host_caps())
        st.save_sims(ids)
        return ids

    def sim_options(self, name, lang=None):
        """The simulator choices with the fit of each: [{id, name, screen, fits, why, on}]."""
        self.proj(name)                               # 404 for an app that does not exist
        spec = self.spec_of(name)
        if spec is None:
            raise EngineError("讀不了這個小專案的 app.toml", 409)
        return sims.options(spec, sims.models(), set(self.sims_of(name)), sims.host_caps(), lang)

    async def set_sims(self, name, ids):
        """Change the simulators. A model that is unknown or that the app does not fit is refused as a whole; a running field follows at once."""
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise EngineError("sims 要是型號 id 的清單")
        by_id = {o["id"]: o for o in self.sim_options(name)}
        ids = list(dict.fromkeys(ids))
        for i in ids:
            if i not in by_id:
                raise EngineError("沒有這個型號：%s" % i, 404)
            if not by_id[i]["fits"]:
                raise EngineError("%s 放不下：%s" % (by_id[i]["name"], by_id[i]["why"]), 409)
        self.proj(name).store.save_sims(ids)
        f = self.field_of(name)
        if f is not None:
            await f.sync_sims(ids)
            if self.proj(name).status not in ("running", "queued"):
                await f.start_app()             # the app binds "all screens" when it starts: run it again so it sees the new set (a round restarts it anyway)
        return ids

    def sims_text(self, name):
        by_id = {m["id"]: m for m in sims.models()}
        return "；".join(sims.describe(by_id[i]) for i in self.sims_of(name) if i in by_id)

    # ------------------------------------------------------------------ 對外：做

    async def create(self, text):
        text = (text or "").strip()
        if not text:
            raise EngineError("先說想做什麼")
        name = await self._unique_name(text)
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            scaffold.create(name, base=self.root)          # 資料夾＋自己的 git repo＋第一個 commit
        except ValueError as e:
            raise EngineError(str(e)) from None
        st = store.Store(self.root, name)
        st.init()
        st.save_meta(created_by_vibe=True, title="", sentence=text, status="idle", rounds=0)
        self.projects.pop(name, None)
        await self.say(name, text)
        return name

    async def say(self, name, text, choice=None):
        p = self.proj(name)
        text = (text or "").strip()
        if not text:
            raise EngineError("先說一句話")
        if self._closed:
            raise EngineError("工作台正在關閉", 503)
        m = PREV_RE.match(text) or VER_RE.match(text)
        if m and p.store.versions:
            if p.status in ("running", "queued"):
                raise EngineError("上一輪還沒結束，等它做完再回到上一版（或先按停止）", 409)
            n = int(m.group(1)) if VER_RE.match(text) else self._previous_version(p)
            if n is None:
                raise EngineError("已經是最早的版本了", 409)
            rnd = (p.store.meta.get("rounds", 0) or 0) + 1
            e = p.store.add("user", text=text, round=rnd)
            self._emit_entry(p, e)
            await self._revert(p, n)
            return {"queued": False, "round": rnd}
        p.queue.append({"text": text, "choice": choice})
        rnd = (p.store.meta.get("rounds", 0) or 0) + len(p.queue)  # 這句話會是第幾輪：已經開始的＋前面排隊的
        ent = p.store.add("user", text=text, round=rnd, **({"choice": choice} if choice else {}))
        self._emit_entry(p, ent)
        if choice and choice.get("entry"):
            patched = p.store.patch(choice["entry"], chosen=choice.get("index"))
            if patched:
                self.broadcast({"project": name, "type": "patch", "id": patched["id"], "set": {"chosen": choice.get("index")}})
        p.store.save_meta(sentence=text)
        if p.worker is None or p.worker.done():
            self._set_status(p, "queued" if self._busy() >= self.cfg["limits"]["max_concurrent_rounds"] else "running")
            p.worker = asyncio.ensure_future(self._work(p))
        else:
            self._set_status(p, p.status, queued=len(p.queue))
        return {"queued": True, "round": rnd, "position": len(p.queue)}

    async def stop(self, name):
        p = self.proj(name)
        p.queue.clear()
        if p.runner is not None:
            p.runner.stop()
        self._set_status(p, p.status)
        return {"ok": True}

    async def revert(self, name, n):
        p = self.proj(name)
        if p.status in ("running", "queued"):
            raise EngineError("上一輪還沒結束，等它做完再回到這一版（或先按停止）", 409)
        v = p.store.version(int(n))
        if v is None:
            raise EngineError("沒有第 %s 版" % n, 404)
        e = p.store.add("user", text="回到第 %d 版" % v["n"], round=(p.store.meta.get("rounds", 0) or 0) + 1)
        self._emit_entry(p, e)
        await self._revert(p, v["n"])

    async def open_field(self, name):
        p = self.proj(name)
        f = await self._field(p)
        if p.status not in ("running", "queued"):
            ok, err = await f.start_app()
        return f

    def field_of(self, name):
        f = self.fields.get(name)
        return f if f is not None and f.started else None

    async def close(self):
        self._closed = True
        if self._janitor:
            self._janitor.cancel()
        for p in self.projects.values():
            p.queue.clear()
            if p.runner is not None:
                p.runner.stop()
        for p in self.projects.values():
            if p.worker is not None:
                try:
                    await asyncio.wait_for(p.worker, 8)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                    p.worker.cancel()
        for f in list(self.fields.values()):
            await f.stop()
        self.fields.clear()

    # ------------------------------------------------------------------ 內部：狀態與廣播

    def _busy(self):
        return sum(1 for p in self.projects.values() if p.status == "running")

    def _set_status(self, p, status, **extra):
        p.status = status
        p.store.save_meta(status=status)
        self.broadcast({"project": p.name, "type": "status", "status": status, "queued": len(p.queue),
                        "title": p.store.meta.get("title") or p.name, **extra})

    def _emit_entry(self, p, entry):
        self.broadcast({"project": p.name, "type": "entry", "entry": self._public_entry(p.name, entry)})

    def _emit_versions(self, p):
        self.broadcast({"project": p.name, "type": "versions", "versions": [self._public_version(p.name, v) for v in p.store.versions]})

    def _step(self, p, rnd, ev):
        ev = dict(ev)
        ev["sk"] = ev.pop("kind")                     # 進度的種類（寫檔、設計圖、模擬…）；entry 本身的 kind 是 step
        e = p.store.add("step", round=rnd, **ev)
        self._emit_entry(p, e)
        return e

    def _previous_version(self, p):
        cur = p.store.versions[-1]
        src = cur["n"] if cur.get("reverted_from") is None else cur["reverted_from"]
        prev = [v["n"] for v in p.store.versions if v["n"] < src]
        return prev[-1] if prev else None

    # ------------------------------------------------------------------ 內部：名稱

    async def _unique_name(self, text):
        slug = await self._slug_from_agent(text) or "app-%s" % secrets.token_hex(2)
        base, name, i = slug, slug, 1
        while (self.root / name).exists() or name in scaffold.RESERVED:
            i += 1
            name = "%s-%d" % (base[:28], i)
        return name

    async def _slug_from_agent(self, text):
        n = self.cfg["naming"]
        if not n["enabled"] or not n["argv"]:
            return None
        argv = [a.replace("{model}", n["model"]) for a in n["argv"]]
        prompt = ("為下面這句話想做的小東西取一個英文資料夾名稱：1 到 2 個小寫英文單字，用 - 連接（例如 countdown 或 daily-weather）；名稱要短。"
                  "只回名稱，不要任何其他字。\n\n句子：" + text[:200])
        env = agent_mod.build_env(self.cfg)
        try:
            p = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.DEVNULL, env=env, cwd=str(self.root),
                                                     start_new_session=True)
            out, _ = await asyncio.wait_for(p.communicate(prompt.encode()), n["timeout_seconds"])
        except (OSError, asyncio.TimeoutError):
            return None
        m = SLUG_RE.search(out.decode("utf-8", "replace").strip().lower())
        return m.group(0)[:30] if m and p.returncode == 0 else None

    # ------------------------------------------------------------------ 內部：模擬場

    async def _field(self, p):
        """這個小專案的模擬場（沒有就開）。同時有人要（一輪開始、使用者打開頁面）時共用同一個，不會開兩個。"""
        f = self.fields.get(p.name)
        if f is None:
            lim = self.cfg["limits"]["max_fields"]
            live = [x for x in self.fields.values() if x.started]
            while len(live) >= lim:
                idle = [x for x in live if self.projects.get(x.name) is None or self.projects[x.name].status not in ("running", "queued")]
                if not idle:
                    raise EngineError("同時開著的模擬場已經到上限（%d）了，等其中一個小專案做完再開" % lim, 409)
                victim = min(idle, key=lambda x: x.last_used)
                await victim.stop()
                live.remove(victim)
            f = self.fields.get(p.name)
            if f is None:
                f = self.fields[p.name] = Field(self.root, p.name, self.cfg, self.sims_of(p.name), code_root=self.code_root)
        await f.start()                       # 已經開著就什麼也不做（有鎖）
        f.touch()
        if self._janitor is None:
            self._janitor = asyncio.ensure_future(self._reap_idle())
        return f

    async def _reap_idle(self):
        try:
            while True:
                await asyncio.sleep(10)
                lim = self.cfg["limits"]["field_idle_seconds"]
                for f in list(self.fields.values()):
                    pr = self.projects.get(f.name)
                    busy = pr is not None and pr.status in ("running", "queued")
                    watching = f.wb is not None and any(not s.closed for s in f.wb.streams)
                    if f.started and not busy and not watching and time.monotonic() - f.last_used > lim:
                        await f.stop()
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------------------------ 內部：一輪

    async def _work(self, p):
        try:
            while p.queue and not self._closed:
                item = p.queue.pop(0)
                sem = self._semaphore()
                if sem.locked():
                    self._set_status(p, "queued", queued=len(p.queue))
                async with sem:
                    self._set_status(p, "running", queued=len(p.queue))
                    try:
                        await self._round(p, item)
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001  一輪出事不能讓整個工作台掛掉
                        e2 = p.store.add("result", status="failed", text="工作台自己出錯了：%s: %s" % (type(e).__name__, e))
                        self._emit_entry(p, e2)
                        self._set_status(p, "failed")
        finally:
            p.worker = None
            if p.status in ("running", "queued"):
                self._set_status(p, "idle")

    def _semaphore(self):
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.cfg["limits"]["max_concurrent_rounds"])
        return self._sem

    def build_prompt(self, p, text, fix=None):
        m = p.store.meta
        new = bool(m.get("created_by_vibe")) and not any(v.get("ok") for v in p.store.versions)
        lines = ["小專案：%s/（%s）" % (p.name, "全新的，已經有範本的 app.toml 和 main.lua" if new else "已經存在，在它上面改"),
                 "目標裝置：" + self.sims_text(p.name),
                 "模擬場裡的節點：%s、host（主機服務：有 raster.text；外掛帶的服務節點也在）" % "、".join(sims.node_name(i) for i in self.sims_of(p.name))]
        if fix:
            lines += ["", "工作台自己驗證了這個小專案（從模擬節點讀回畫面，不是採信你的說法），沒通過：", *["- " + x for x in fix],
                      "請修好；修完用 bin/weave vibe check 自己再確認一次，再用一兩句話告訴使用者結果。"]
        else:
            lines += ["", "使用者說：「%s」" % text]
        return "\n".join(lines)

    async def _round(self, p, item):
        st, name = p.store, p.name
        rnd = st.meta.get("rounds", 0) + 1
        st.save_meta(rounds=rnd)
        sentence = item["text"]
        lim = self.cfg["limits"]
        p.round_t0 = time.monotonic()
        tr = events.Translator(name, self._board_name)
        agg = {"cost": 0.0, "have_cost": False, "agent_s": 0.0, "turns": 0, "calls": 0, "usage": {}}
        self._step(p, rnd, {"kind": "start", "text": "開始處理：" + sentence[:60], "lvl": "info", "main": True, "detail": None})
        try:
            field = await self._field(p)
            await field.start_app()
        except EngineError as e:
            self._finish(p, rnd, "failed", str(e), agg)
            return
        try:
            await store.ensure_repo(st.app_dir)
        except RuntimeError as e:
            self._finish(p, rnd, "failed", "這個小專案還不是 git repo，也建不起來：%s" % e, agg)
            return
        if not st.versions and not st.meta.get("created_by_vibe") and await store.last_commit_of(st.app_dir):
            await self._baseline(p, field)
        before = await store.dirty_outside(self.root, name)
        head0 = await store.head(st.app_dir)
        digest0 = tree_digest(st.app_dir)
        versions0 = len(st.versions)
        out_dir = self.root / "out" / "vibe" / name
        reply_path = out_dir / ("reply-%d.json" % rnd)
        out_dir.mkdir(parents=True, exist_ok=True)
        if reply_path.exists():
            reply_path.unlink()
        fix, attempt, final = None, 0, None
        while True:
            call = agg["calls"] + 1
            session = st.meta.get("session")
            resume = bool(st.meta.get("session_started"))
            if not session:
                session = agent_mod.new_session()
                st.save_meta(session=session, session_started=False)
            argv, stdin = agent_mod.build_command(self.cfg, root=self.root, code_root=self.code_root, app=name,
                                                  session=session, resume=resume, prompt=self.build_prompt(p, sentence, fix),
                                                  max_budget=lim["max_budget_usd"])
            env = agent_mod.build_env(self.cfg, WEAVE_HUB_FILE=field.hub_file, WEAVE_VIBE_APP=name, WEAVE_VIBE_OUT=out_dir,
                                      WEAVE_VIBE_REPLY=reply_path, EW_VIBE_ROOT=self.root, EW_VIBE_CODE_ROOT=self.code_root, EW_VIBE_APP=name)
            denied = [0]

            def on_msg(msg, rnd=rnd):
                for ev in tr.feed(msg):
                    if ev["kind"] == "blocked":
                        denied[0] += 1
                    self._step(p, rnd, ev)
            p.runner = agent_mod.Runner()
            st.init()
            res = await p.runner.run(argv, stdin, env, self.root, on_msg, lim["timeout_seconds"], lim["max_turns"],
                                     raw_path=st.path("raw", "round-%d-%d.jsonl" % (rnd, call)))
            p.runner = None
            agg["calls"] += 1
            agg["agent_s"] += res.seconds
            agg["turns"] += res.turns
            if res.cost_usd is not None:
                # 實測：接續同一個 session 時，agent 輸出的 total_cost_usd（和 modelUsage）是整個 session 累計的；
                # 只有 usage 是這一次呼叫自己的。所以這一次的費用 = 累計 - 上一次的累計。
                prev = (st.meta.get("session_cost") or 0.0) if resume else 0.0
                agg["cost"] += res.cost_usd - prev if res.cost_usd >= prev else res.cost_usd
                agg["have_cost"] = True
                st.save_meta(session_cost=res.cost_usd)
            for k, v in (res.usage or {}).items():
                if isinstance(v, (int, float)):
                    agg["usage"][k] = agg["usage"].get(k, 0) + v
            if res.session_id:
                st.save_meta(session=res.session_id, session_started=True)
            self._step(p, rnd, events.finish_event(res))
            # ---- 越界檢查
            after = await store.dirty_outside(self.root, name)
            fixed, stuck = await store.undo_outside(self.root, before, after)
            head1 = await store.head(st.app_dir)
            if fixed or stuck or head1 != head0:
                msg = "agent 動了 %s/ 以外的東西（%s），這一輪不算數" % (name, "、".join((fixed + stuck)[:4]) or "git 的歷史")
                self._step(p, rnd, {"kind": "blocked", "text": msg + ("；已自動還原" if fixed and not stuck else ""), "lvl": "error",
                                    "main": True, "detail": json.dumps({"還原": fixed, "還原不了": stuck})})
                final = ("failed", "agent 越界修改了別的檔案（%s）。%s" % ("、".join((fixed + stuck)[:4]), "已經自動還原。" if not stuck else "有些還原不了，請檢查那些 app 的 git status。"))
                break
            if res.killed == "stopped":
                final = ("stopped", "已停止。")
                break
            if not res.ok:
                if res.raw_error:
                    st.add("error_raw", round=rnd, text=res.raw_error[:2000])
                final = ("failed", "agent 沒有做完：%s" % res.error)
                break
            if res.text:
                e = st.add("reply", round=rnd, text=res.text)
                self._emit_entry(p, e)
            rep = self._read_reply(reply_path)
            if rep.get("title"):
                st.save_meta(title=str(rep["title"])[:30])
            for nd in rep.get("needs", []):
                st.add_need(nd["what"], nd.get("why", ""))
                e = st.add("needs", round=rnd, what=nd["what"], why=nd.get("why", ""))
                self._emit_entry(p, e)
            if rep.get("designs") or rep.get("choice"):
                self._ask(p, rnd, rep)
                final = ("waiting", "等你選。")
                break
            if tree_digest(st.app_dir) == digest0 and not st.meta.get("unversioned"):
                final = ("needs" if rep.get("needs") else "answered", "沒有改動任何檔案。")
                break
            verdict = await self._judge(p, field, out_dir)
            if verdict["ok"]:
                await self._version(p, rnd, sentence, verdict, ok=True)
                final = ("ok", "完成。")
                break
            attempt += 1
            probs = [x for x in verdict["problems"] if x["sev"] == "error"]
            self._step(p, rnd, {"kind": "sim", "text": "工作台讀回畫面驗證沒通過：" + "；".join(x["text"].split("（原話")[0] for x in probs[:3]),
                                "lvl": "error", "main": True, "detail": "\n".join(check_mod.lines(verdict))})
            if attempt > lim["max_fix_attempts"]:
                await self._version(p, rnd, sentence, verdict, ok=False)
                final = ("failed", "自動修正了 %d 次還是不行，卡在：%s" % (lim["max_fix_attempts"], "；".join(x["text"].split("（原話")[0] for x in probs[:3])))
                break
            self._step(p, rnd, {"kind": "fix", "text": "自動修正（第 %d 次，最多 %d 次）" % (attempt, lim["max_fix_attempts"]), "lvl": "info", "main": True, "detail": None})
            fix = [self._problem_text(x) for x in probs[:6]]
        st.save_meta(unversioned=bool(len(st.versions) == versions0 and tree_digest(st.app_dir) != digest0) or
                     (bool(st.meta.get("unversioned")) and len(st.versions) == versions0))
        self._finish(p, rnd, final[0], final[1], agg, attempts=attempt)

    @staticmethod
    def _problem_text(x):
        t = x["text"]
        if x.get("outline"):
            t += "（輪廓圖：%s）" % x["outline"]
        for e in x.get("elements", [])[:4]:
            t += "；第 %d 個元素（%s）%s" % (e["n"], e["kind"], e["reason"])
        return t

    def _ask(self, p, rnd, rep):
        st = p.store
        if rep.get("designs"):
            d = rep["designs"]
            opts = []
            for i, o in enumerate(d["options"]):
                files, imgs = [], []
                for j, img in enumerate(o.get("images", [])):
                    src = Path(img) if Path(img).is_absolute() else self.root / img
                    if src.is_file():
                        (st.dir / "designs").mkdir(parents=True, exist_ok=True)
                        fn = "designs/r%d-%d-%d.png" % (rnd, i + 1, j + 1)
                        shutil.copyfile(src, st.dir / fn)
                        files.append(fn)
                        imgs.append(dict(self._shape(st.dir / fn, p.name), file=fn))
                opts.append({"title": o["title"], "desc": o.get("desc", ""), "files": files, "imgs": imgs})
            e = st.add("designs", round=rnd, question=d.get("question", ""), options=opts, chosen=None)
        else:
            c = rep["choice"]
            e = st.add("choice", round=rnd, question=c["question"], options=c["options"], chosen=None)
        self._emit_entry(p, e)

    @staticmethod
    def _board_name(model_id):
        return next((m["name"] for m in sims.models() if m["id"] == model_id), str(model_id))

    def _shape(self, path, name):
        """設計圖是哪種螢幕：用圖的尺寸對照這個小專案選的型號（沒有符合的再找整個型號庫）；慢速刷新的當電子紙，其他當 LCD。"""
        try:
            from PIL import Image
            with Image.open(path) as im:
                w, h = im.size
        except Exception:  # noqa: BLE001
            return {"width": None, "height": None, "refresh": "fast"}
        mine = set(self.sims_of(name))
        for m in sorted(sims.models(), key=lambda m: m["id"] not in mine):
            scr = m["screen"]
            if scr and (scr["width"], scr["height"]) == (w, h):
                return {"width": w, "height": h, "refresh": scr["refresh"], "node": sims.node_name(m["id"])}
        return {"width": w, "height": h, "refresh": "fast"}

    @staticmethod
    def _read_reply(path):
        try:
            d = json.loads(Path(path).read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _finish(self, p, rnd, status, text, agg, attempts=0):
        st = p.store
        total = round(time.monotonic() - (p.round_t0 or time.monotonic()), 1)
        u = agg["usage"]
        e = st.add("result", round=rnd, status=status, text=text, seconds=total, agent_seconds=round(agg["agent_s"], 1),
                   cost_usd=round(agg["cost"], 4) if agg["have_cost"] else None, turns=agg["turns"], calls=agg["calls"],
                   attempts=attempts, tokens={"in": u.get("input_tokens"), "out": u.get("output_tokens"),
                                              "cache_read": u.get("cache_read_input_tokens"),
                                              "cache_write": u.get("cache_creation_input_tokens")} if u else None)
        self._emit_entry(p, e)
        self._set_status(p, {"ok": "idle", "answered": "idle", "waiting": "waiting", "needs": "needs_platform",
                             "stopped": "stopped", "failed": "failed"}.get(status, "idle"))

    # ------------------------------------------------------------------ 內部：判斷與版本

    async def _judge(self, p, field, out_dir):
        self._step(p, p.store.meta.get("rounds", 0), {"kind": "sim", "text": "工作台在模擬場重跑，從每個螢幕讀回畫面", "lvl": "info",
                                                      "main": True, "detail": None})
        try:
            return await check_mod.run_check(field.info, p.name, out_dir / "shots", restart=True, timeout=self.check_timeout, name="vibe-judge",
                                             app_dir=self.root / p.name)
        except check_mod.CheckError as e:
            return {"ok": False, "app": p.name, "state": "failed", "screens": [], "logs": [], "seconds": 0,
                    "problems": [{"sev": "error", "kind": "check", "text": str(e), "node": None}]}

    async def _version(self, p, rnd, sentence, verdict, ok, reverted_from=None, baseline=False, message=None, commit=None):
        st = p.store
        sha = commit if commit is not None else await store.commit_app(st.app_dir, message or sentence)
        if sha is None and not baseline:
            sha = await store.last_commit_of(st.app_dir)
        n_next = (st.versions[-1]["n"] + 1) if st.versions else (0 if baseline else 1)
        thumbs = st.save_thumbs(n_next, verdict.get("screens", [])) if verdict else []
        v = st.add_version(commit=sha, sentence=sentence, ok=ok, thumbs=thumbs, round=rnd, baseline=baseline or None,
                           reverted_from=reverted_from,
                           problems=[x["text"] for x in (verdict or {}).get("problems", []) if x["sev"] == "error"][:4])
        e = st.add("version", round=rnd, n=v["n"], ok=ok, sentence=sentence, thumbs=thumbs, commit=(sha or "")[:8],
                   reverted_from=reverted_from)
        self._emit_entry(p, e)
        self._emit_versions(p)
        return v

    async def _baseline(self, p, field):
        """既有小專案第一次被改之前，把「原本的版本」記成第 0 版（含縮圖），之後才回得去。"""
        sha = await store.last_commit_of(p.store.app_dir)
        out_dir = self.root / "out" / "vibe" / p.name
        verdict = await self._judge(p, field, out_dir)
        await self._version(p, 0, "原本的版本", verdict, ok=verdict["ok"], baseline=True, commit=sha)

    async def _revert(self, p, n):
        st, name = p.store, p.name
        v = st.version(n)
        rnd = st.meta.get("rounds", 0) + 1
        st.save_meta(rounds=rnd)
        self._set_status(p, "running")
        p.round_t0 = time.monotonic()
        try:
            field = await self._field(p)
            await store.restore_app(st.app_dir, v["commit"])
            verdict = await self._judge(p, field, self.root / "out" / "vibe" / name)
            sentence = "回到第 %d 版" % n
            await self._version(p, rnd, sentence, verdict, ok=verdict["ok"], reverted_from=n,
                                message="回到第 %d 版：%s" % (n, v["sentence"]))
            e = st.add("result", round=rnd, status="ok" if verdict["ok"] else "failed",
                       text="已經回到第 %d 版的內容（新增一個版本，歷史沒有被改寫）。" % n if verdict["ok"] else "回到第 %d 版了，但模擬場讀回的畫面有問題：%s" % (n, "；".join(x["text"] for x in verdict["problems"][:2])),
                       seconds=round(time.monotonic() - p.round_t0, 1), cost_usd=0, turns=0, calls=0, attempts=0, tokens=None)
            self._emit_entry(p, e)
            self._set_status(p, "idle" if verdict["ok"] else "failed")
        except Exception as ex:  # noqa: BLE001
            e = st.add("result", round=rnd, status="failed", text="回到第 %d 版失敗：%s" % (n, ex))
            self._emit_entry(p, e)
            self._set_status(p, "failed")
