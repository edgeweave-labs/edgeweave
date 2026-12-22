"""The workbench's AI model generation and link import (workbench/boardapi.py, boardjobs.py) over HTTP, with the fake agent: progress while it
runs, the result in both languages, one job at a time, the refusals, stop. No real agent, no network."""
import asyncio
import base64
import http.server
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from cli import fetch, modelfetch
from tests.support import build
from tests.support_boardai import GOOD_CALL, WIKI, BoardAiCase, fixture, test_config
from tests.test_workbench_boards import Client
from vibe import agent as vagent
from workbench import boardapi
from workbench.boardjobs import BoardJobs
from workbench.core import WorkbenchError
from workbench.httpd import HttpError, Server


class Api(BoardAiCase, unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        build("build/libweave_scene.so")

    async def asyncSetUp(self):
        BoardAiCase.setUp(self)
        self.srv = Server("127.0.0.1", 0)
        self.jobs = BoardJobs(cfg=test_config(), workroot=str(self.work_root))

        def wrap(fn):
            async def inner(req, *a):
                try:
                    return await fn(req, *a)
                except WorkbenchError as e:
                    raise HttpError(e.status, str(e)) from None
            return inner
        boardapi.mount(None, lambda pat: (lambda fn: self.srv.route("GET", pat)(wrap(fn))),
                       lambda pat: (lambda fn: self.srv.route("POST", pat)(wrap(fn))), jobs=self.jobs)
        await self.srv.start()
        self.addAsyncCleanup(self.srv.stop)
        self.c = Client(self.srv.port)

    async def finish(self, jid, lang="", limit=40):
        for _ in range(limit * 10):
            st, v = await self.c.get("/api/models/generate/%s%s" % (jid, ("?lang=" + lang) if lang else ""))
            self.assertEqual(st, 200)
            if v["status"] != "running":
                return v
            await asyncio.sleep(0.1)
        self.fail("the job did not finish")

    async def test_the_list_says_the_ai_and_the_link_entries_are_available(self):
        st, d = await self.c.get("/api/models")
        self.assertEqual((d["ai_generate"], d["import_link"]), ({"available": True}, {"available": True}))
        self.jobs.cfg["agent"]["argv"] = ["/nonexistent/agent"]
        st, d = await self.c.get("/api/models")
        self.assertEqual(d["ai_generate"], {"available": False})

    async def test_generate_shows_progress_then_the_result_and_the_draft_is_in_the_library(self):
        self.script([{"fetch": WIKI, "doc": "acme-wiki.html"}, {"sleep": 0.3}, {"read": "uploads/ACME_datasheet.txt"}, {"search": "ACME schematic"},
                     {"write_fixture": "partial.toml"}, {"result": "done"}])
        st, r = await self.c.post("/api/models/generate", {"name": "ACME ePaper 2.9", "urls": [WIKI],
                                                          "files": [{"name": "ACME datasheet.txt", "data": base64.b64encode(b"datasheet").decode()}]})
        self.assertEqual((st, r["ok"]), (200, True), r)
        v = await self.finish(r["job"], "zh-TW")
        self.assertEqual(v["status"], "done", v)
        texts = [e["text"] for e in v["events"]]
        self.assertIn("正在讀 " + WIKI, texts)
        self.assertIn("正在讀檔案 ACME_datasheet.txt", texts)
        self.assertIn("正在搜尋：ACME schematic", texts)
        self.assertEqual(texts[0], "開始讀「ACME ePaper 2.9」的文件")
        self.assertEqual(texts[-1], "完成：acme-epaper-2-9")
        res = v["result"]
        self.assertEqual((res["ok"], res["id"], res["status"], res["revision_uncertain"], res["conflicts"]), (True, "acme-epaper-2-9", "draft", True, 1))
        self.assertIn("版次不明", res["summary"])
        self.assertEqual(res["render"]["status"], "ok")
        self.assertIn("測試畫面", res["render"]["text"])
        self.assertEqual(res["docs"], [WIKI, "ACME_datasheet.txt"])
        # the same job in English; "since" gives only the new events
        st, v2 = await self.c.get("/api/models/generate/%s?lang=en" % r["job"])
        self.assertIn("Reading " + WIKI, [e["text"] for e in v2["events"]])
        self.assertIn("Revision unknown", v2["result"]["summary"])
        st, v3 = await self.c.get("/api/models/generate/%s?since=%d" % (r["job"], v["next"] - 1))
        self.assertEqual(len(v3["events"]), 1)
        # the draft is a normal model: listed, with the revision mark, its detail has the conflicts
        st, d = await self.c.get("/api/models")
        m = next(x for x in d["models"] if x["id"] == "acme-epaper-2-9")
        self.assertEqual((m["origin"], m["status"], m["revision_uncertain"], m["valid"]), ("mine", "draft", True, True))
        st, d = await self.c.get("/api/models/acme-epaper-2-9")
        mv = d["model"]
        self.assertEqual(mv["conflicts"][0]["field"], "pins.epd.busy")
        self.assertEqual([c["says"] for c in mv["conflicts"][0]["claims"]], ["GPIO13", "GPIO14"])
        self.assertTrue(mv["revision_uncertain"])
        self.assertIn("revision", mv["todo"])
        self.assertTrue(any(s["field"] == "pins.epd.mosi" and s["confidence"] == "official" for s in mv["sources"]))

    async def test_a_clean_run_has_nothing_to_confirm(self):
        self.script(GOOD_CALL)
        st, r = await self.c.post("/api/models/generate", {"name": "", "urls": WIKI})        # urls may also be one text with spaces/newlines
        v = await self.finish(r["job"])
        self.assertEqual((v["result"]["todo_count"], v["result"]["revision_uncertain"], v["result"]["conflicts"]), (0, False, 0))
        self.assertEqual(v["docs"], 2)

    async def test_one_job_at_a_time(self):
        self.script([{"sleep": 1.5}, {"write_fixture": "complete.toml"}, {"result": "ok"}])
        st, r = await self.c.post("/api/models/generate", {"name": "A", "urls": [WIKI]})
        self.assertEqual(st, 200)
        st, busy = await self.c.post("/api/models/generate?lang=zh-TW", {"name": "B", "urls": [WIKI]})
        self.assertEqual((st, busy["ok"], busy["code"]), (409, False, "busy"))
        self.assertEqual(busy["error"], "現在正在產生另一個型號，請等它做完。")
        v = await self.finish(r["job"])
        self.assertEqual(v["status"], "done")
        self.script(GOOD_CALL)
        st, r2 = await self.c.post("/api/models/generate", {"name": "B", "urls": [WIKI]})
        self.assertEqual(st, 200)
        await self.finish(r2["job"])

    async def test_refusals_come_back_at_once_in_the_page_language(self):
        cases = [({"name": "", "urls": []}, "no_input", "Give the board's name and at least one link or file."),
                 ({"name": "x", "urls": ["ftp://example.com/x"]}, "bad_url", "ftp://example.com/x is not a web link. Use an address that starts with http:// or https://."),
                 ({"name": "x", "urls": ["http://192.0.2.5/"]}, "url_internal", None),
                 ({"name": "x", "urls": [WIKI], "files": [{"name": "run.sh", "data": base64.b64encode(b"x").decode()}]}, "bad_file_type", None),
                 ({"name": "x", "urls": [WIKI], "files": [{"name": "a.txt", "data": "***not base64***"}]}, "bad_request", None),
                 ({"name": "x", "urls": [WIKI], "files": ["a.txt"]}, "bad_request", None)]
        for body, code, text in cases:
            with self.subTest(code=code):
                st, r = await self.c.post("/api/models/generate", body)
                self.assertEqual((st, r["ok"], r["code"]), (400, False, code), r)
                if text:
                    self.assertEqual(r["error"], text)
        st, r = await self.c.post("/api/models/generate?lang=zh-TW", {"name": "x", "urls": ["http://127.0.0.1/"]})
        self.assertIn("你自己網路裡的位址", r["error"])
        self.assertEqual(self.jobs.running(), None)

    async def test_no_agent_program_is_a_plain_refusal(self):
        self.jobs.cfg["agent"]["argv"] = ["/nonexistent/agent"]
        st, r = await self.c.post("/api/models/generate", {"name": "x", "urls": [WIKI]})
        self.assertEqual((st, r["code"]), (400, "no_agent"))
        self.assertIn("/nonexistent/agent", r["error"])

    async def test_a_failed_run_says_why_and_what_to_do(self):
        self.script([{"error": "quota exhausted"}])
        st, r = await self.c.post("/api/models/generate", {"name": "x", "urls": [WIKI]})
        v = await self.finish(r["job"])
        self.assertEqual((v["status"], v["result"]["ok"], v["result"]["code"]), ("failed", False, "agent_failed"))
        self.assertIn("quota exhausted", v["result"]["error"])
        self.script([{"write_fixture": "invalid.toml"}, {"result": "x"}])
        self.jobs.cfg["board_research"]["max_fix_attempts"] = 0
        st, r = await self.c.post("/api/models/generate?lang=zh-TW", {"name": "x", "urls": [WIKI]})
        v = await self.finish(r["job"], "zh-TW")
        res = v["result"]
        self.assertEqual((res["code"], res["problems"][0]["path"]), ("invalid", "capability[0].kind"))
        self.assertIn("沒有存成型號", res["error"])
        self.assertTrue(Path(res["kept_at"]).exists())

    async def test_stop(self):
        self.script([{"sleep": 20}, {"result": "late"}])
        st, r = await self.c.post("/api/models/generate", {"name": "x", "urls": [WIKI]})
        await asyncio.sleep(1.0)
        st, s = await self.c.post("/api/models/generate/%s/stop" % r["job"], {})
        self.assertEqual((st, s["ok"]), (200, True))
        v = await self.finish(r["job"])
        self.assertEqual((v["status"], v["result"]["code"]), ("stopped", "stopped"))
        self.assertEqual(list(self.work_root.iterdir()), [])

    async def test_an_unknown_job(self):
        st, v = await self.c.get("/api/models/generate/deadbeef?lang=zh-TW")
        self.assertEqual((st, v["code"]), (404, "job_gone"))
        st, v = await self.c.post("/api/models/generate/deadbeef/stop", {})
        self.assertEqual(st, 404)

    async def test_a_pasted_link_is_downloaded_and_its_document_is_what_the_agent_gets(self):
        """The whole way, nothing in between replaced: the request of the page, the check and the download, the document in the agent's folder and in its task. Only the name server is not asked:
        the name of the link is this test's own server."""
        pdf = b"%PDF-1.7 the schematic of the board"
        files = {"/wiki": (b'<a href="/files/sch_v1.pdf">schematic</a>', "text/html"), "/files/sch_v1.pdf": (pdf, "application/pdf")}
        asked, given = [], []

        class Site(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                body, kind = files[self.path]
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (site.shutdown(), site.server_close()))

        class Agent(vagent.Runner):
            async def run(self, argv, stdin, env, cwd, *a, **kw):
                given.append((stdin, {p.name: p.read_bytes() for p in (Path(cwd) / "uploads").iterdir()}))
                return await super().run(argv, stdin, env, cwd, *a, **kw)
        self.jobs.cfg, self.jobs.runner_factory = test_config(max_prefetch=4), Agent
        self.script([{"read": "uploads/sch_v1.pdf"}, {"write_fixture": "complete.toml"}, {"result": "ok"}])
        with mock.patch.object(fetch, "check_url", autospec=True, return_value=("wiki.example.com", site.server_address[1], ["127.0.0.1"])):
            st, r = await self.c.post("/api/models/generate", {"name": "ACME ePaper 2.9", "urls": ["http://wiki.example.com/wiki"]})
            self.assertEqual((st, r["ok"]), (200, True), r)
            v = await self.finish(r["job"], "en")
        self.assertEqual(v["status"], "done", v)
        self.assertEqual(asked, ["/wiki", "/files/sch_v1.pdf"])
        self.assertEqual(given[0][1], {"sch_v1.pdf": pdf})
        self.assertIn("uploads/sch_v1.pdf  (from http://wiki.example.com/files/sch_v1.pdf)", given[0][0])
        self.assertIn("http://wiki.example.com/files/sch_v1.pdf", v["result"]["docs"])

    async def test_stopping_while_a_document_is_downloaded_does_not_start_the_agent(self):
        started = []

        def slow(urls, n, size):
            self.jobs.stop(next(iter(self.jobs.jobs)))
            return []
        self.jobs.cfg, self.jobs.runner_factory = test_config(max_prefetch=4), lambda: started.append(1) or vagent.Runner()
        self.script(GOOD_CALL)
        with mock.patch("boardai.prefetch.prefetch", slow):
            st, r = await self.c.post("/api/models/generate", {"urls": [WIKI]})
            v = await self.finish(r["job"], "en")
        self.assertEqual((v["status"], started), ("stopped", []))

    async def test_import_from_a_link_is_the_same_import(self):
        with mock.patch.object(modelfetch, "fetch_text", return_value=fixture("complete.toml")) as f:
            st, r = await self.c.post("/api/models/import-link", {"url": "https://example.com/acme.toml"})
        self.assertEqual((st, r["ok"], r["id"], r["status"]), (200, True, "acme-epaper-2in9", "draft"), r)
        f.assert_called_once_with("https://example.com/acme.toml")
        with mock.patch.object(modelfetch, "fetch_text", return_value=fixture("complete.toml")):
            st, r = await self.c.post("/api/models/import-link", {"url": "https://example.com/acme.toml"})
        self.assertEqual((st, r["code"]), (409, "exists"))
        st, r = await self.c.post("/api/models/import-link?lang=zh-TW", {"url": "http://127.0.0.1/x.toml"})
        self.assertEqual((st, r["code"]), (400, "url_refused"))
        self.assertIn("不連內網位址", r["error"])
        st, r = await self.c.post("/api/models/import-link", {})
        self.assertEqual((st, r["code"]), (400, "url_refused"))


if __name__ == "__main__":
    unittest.main()
