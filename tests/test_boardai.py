"""AI generation of a model (boardai/): the agent's command and permissions, the checks after it, the save as a draft, the refusals.
Never calls a real agent or the network: the agent is tests/fake_board_agent.py, the documents are local fixtures."""
import asyncio
import io
import json
import os
import subprocess
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from boardai import guard as bguard
from cli import boards as board_cli, fetch
from boardai import post, prompt, research
from contract import boardlib, boardprofile as bp
from plugins import library
from tests.support import ROOT, build
from tests.support_boardai import GOOD_CALL, PY, WIKI, BoardAiCase, fixture, test_config
from vibe import config as vconfig


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


class Base(BoardAiCase):
    @classmethod
    def setUpClass(cls):
        build("build/libweave_scene.so")

    def research(self, cfg=None, keep_work=False, **kw):
        events = []
        r = research.Research(cfg or test_config(), on_event=events.append, workroot=str(self.work_root), keep_work=keep_work, **kw)
        r.seen = events
        return r

    def go(self, name="ACME ePaper 2.9", urls=(WIKI,), uploads=(), cfg=None, **kw):
        r = self.research(cfg, **kw)
        return r, run(r.run(name, urls, uploads))


class Generate(Base):
    def test_a_good_run_saves_a_draft_with_everything_reported(self):
        self.script(GOOD_CALL)
        uploads = [("ACME datasheet v1.1.txt", (ROOT / "tests" / "data" / "boardgen" / "acme-datasheet.txt").read_bytes())]
        r, res = self.go(uploads=uploads, keep_work=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["id"], res["status"], res["todo"], res["revision"], res["revision_uncertain"], res["conflicts"]),
                         ("acme-epaper-2-9", "draft", [], "V1.1", False, 0))
        self.assertEqual(res["render"]["status"], "ok")
        self.assertEqual((res["render"]["width"], res["render"]["height"]), (296, 128))
        path = Path(res["path"])
        self.assertEqual(path.parent, self.mine)
        data, problems = bp.load_and_validate(path)
        self.assertEqual((problems, data["status"], data["id"]), ([], "draft", "acme-epaper-2-9"))
        # the progress feed names the documents, in order, once each
        reads = [e["target"] for e in r.seen if e["step"] == "read"]
        self.assertEqual(reads[:2], [WIKI, "https://example.com/files/ACME-EPAPER-2IN9-schematic-v1.1.pdf"])
        self.assertEqual(res["docs"], reads[:2])
        self.assertEqual([e["step"] for e in r.seen][0], "start")
        self.assertEqual([e["step"] for e in r.seen][-1], "done")
        self.assertIn("search", [e["step"] for e in r.seen])
        self.assertIn("write", [e["step"] for e in r.seen])
        # the agent got a work folder with the format, a made-up example and the user's file under a safe name
        work = Path(res["work"])
        call = json.loads((work / "fake-call-0.json").read_text())
        self.assertEqual(call["env"], {"EW_BOARD_WORK": str(work), "EW_BOARD_OUT": str(work / "out" / "draft.toml")})
        self.assertEqual(os.path.realpath(call["cwd"]), os.path.realpath(work))
        for f in ("ref/board-profile.md", "ref/board-profile.schema.json", "ref/capability-kinds.md", "ref/example.toml", "uploads/ACME_datasheet_v1.1.txt"):
            self.assertTrue((work / f).exists(), f)
        self.assertIn("Board to describe: ACME ePaper 2.9", call["prompt"])
        self.assertIn(WIKI, call["prompt"])
        self.assertIn("uploads/ACME_datasheet_v1.1.txt", call["prompt"])
        import shutil
        shutil.rmtree(work)

    def test_the_work_folder_is_removed_unless_kept(self):
        self.script(GOOD_CALL)
        self.go()
        self.assertEqual(list(self.work_root.iterdir()), [])

    def test_a_draft_that_breaks_the_rules_is_saved_yellow_not_trusted(self):
        self.script([{"fetch": WIKI, "doc": "acme-wiki.html"}, {"write_fixture": "partial.toml"}, {"result": "done"}])
        r, res = self.go()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["id"], "acme-epaper-2-9")                      # the id is chosen here, not by the agent
        self.assertEqual(res["status"], "draft")                               # the file said verified
        self.assertTrue(res["revision_uncertain"])
        self.assertEqual(res["revision"], "")
        self.assertEqual(res["conflicts"], 1)
        self.assertEqual(res["added_todo"]["revision"], "no_revision")
        self.assertEqual(res["added_todo"]["pins.epd.sclk"], "no_source")      # no source -> to confirm (the value is kept)
        self.assertIn(res["added_todo"]["pins.epd.busy"], ("conflict", "unknown_confidence"))
        self.assertIn("pins.epd.busy", res["todo"])
        self.assertEqual(res["todo_count"], len(res["todo"]))
        data, problems = bp.load_and_validate(res["path"])
        self.assertEqual(problems, [])
        self.assertEqual(data["status"], "draft")
        self.assertEqual(data["pins"]["epd"]["sclk"], 12)                      # nothing was removed or invented
        self.assertEqual(data["conflicts"][0]["field"], "pins.epd.busy")

    def test_an_invalid_draft_is_sent_back_once_with_the_problems_and_the_same_session(self):
        self.script([{"write_fixture": "invalid.toml"}, {"result": "first"}], [{"write_fixture": "complete.toml"}, {"result": "fixed"}])
        r, res = self.go(keep_work=True)
        self.assertTrue(res["ok"], res)
        work = Path(res["work"])
        first, second = [json.loads((work / ("fake-call-%d.json" % i)).read_text()) for i in (0, 1)]
        self.assertIn("--session-id", first["argv"])
        self.assertIn("--resume", second["argv"])
        self.assertEqual(first["argv"][first["argv"].index("--session-id") + 1], second["argv"][second["argv"].index("--resume") + 1])
        self.assertIn("capability[0].kind", second["prompt"])
        self.assertIn("display.holo", second["prompt"])
        self.assertEqual([e["step"] for e in r.seen if e["step"] in ("check", "fix")], ["check", "fix", "check"])
        import shutil
        shutil.rmtree(work)

    def test_still_invalid_after_the_fix_attempts_nothing_is_saved_but_the_text_is_kept_aside(self):
        self.script([{"write_fixture": "invalid.toml"}, {"result": "x"}])
        r, res = self.go()
        self.assertEqual((res["ok"], res["code"]), (False, "invalid"))
        self.assertTrue(any(p["path"] == "capability[0].kind" for p in res["problems"]))
        self.assertEqual(sorted(p.name for p in self.mine.glob("*.toml")), [])
        self.assertTrue(Path(res["kept_at"]).exists())
        self.assertEqual(Path(res["kept_at"]).parent, self.mine / ".failed")
        self.assertEqual([m["id"] for m in library.list_models() if m["origin"] == "mine"], [])      # the library does not list it

    def test_no_fix_attempts_configured_means_no_second_call(self):
        self.script([{"write_fixture": "invalid.toml"}, {"result": "x"}])
        r, res = self.go(cfg=test_config(max_fix_attempts=0), keep_work=True)
        self.assertEqual(res["code"], "invalid")
        self.assertFalse((Path(self.work_root) / "x").exists())
        self.assertEqual([e["step"] for e in r.seen if e["step"] == "fix"], [])
        import shutil
        for d in self.work_root.iterdir():
            self.assertFalse((d / "fake-call-1.json").exists())
            shutil.rmtree(d)

    def test_a_name_that_is_taken_gets_a_number(self):
        self.script(GOOD_CALL)
        r, res = self.go(name="Seeed reTerminal E1002")
        self.assertEqual(res["id"], "seeed-reterminal-e1002-2")             # the shipped model of that id stays untouched
        self.script(GOOD_CALL)
        r, res = self.go(name="Seeed reTerminal E1002")
        self.assertEqual(res["id"], "seeed-reterminal-e1002-3")

    def test_lazy_mode_one_link_is_enough_and_the_link_names_the_board_until_the_agent_does(self):
        self.script(GOOD_CALL)
        r, res = self.go(name="", urls=(WIKI,))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["name"], "ACME ePaper 2.9")                       # the agent's own name is kept
        self.assertEqual(res["id"], "acme-epaper-2-9")                          # the id follows the agent's name, not the link

    def test_failures_have_a_code_not_a_traceback(self):
        cases = [("agent error", [{"error": "model overloaded"}], "agent_failed"),
                 ("no file", [{"say": "I could not find anything"}, {"result": "nothing"}], "no_output"),
                 ("empty file", [{"write_out": "   \n"}, {"result": "x"}], "no_output"),
                 ("not toml", [{"write_out": "this is = = not toml"}, {"result": "x"}], "invalid")]
        for label, call, code in cases:
            with self.subTest(label):
                self.script(call)
                r, res = self.go(cfg=test_config(max_fix_attempts=0))
                self.assertEqual((res["ok"], res["code"]), (False, code), res)
                self.assertEqual(sorted(p.name for p in self.mine.glob("*.toml")) if self.mine.exists() else [], [])
        self.assertEqual(list(self.work_root.iterdir()), [])

    def test_too_slow_is_a_timeout_and_stop_is_stopped(self):
        self.script([{"sleep": 20}, {"result": "late"}])
        cfg = test_config()
        cfg["board_research"]["timeout_seconds"] = 1
        r, res = self.go(cfg=cfg)
        self.assertEqual((res["ok"], res["code"]), (False, "timeout"))

        async def stopper():
            r = self.research()
            task = asyncio.ensure_future(r.run("ACME", [WIKI]))
            await asyncio.sleep(1.5)
            r.stop()
            return await task
        self.script([{"sleep": 20}, {"result": "late"}])
        res = run(stopper())
        self.assertEqual((res["ok"], res["code"]), (False, "stopped"))

    def test_no_agent_command(self):
        cfg = test_config()
        cfg["agent"]["argv"] = ["/nonexistent/agent-command"]
        r, res = self.go(cfg=cfg)
        self.assertEqual((res["ok"], res["code"], res["params"]["command"]), (False, "no_agent", "/nonexistent/agent-command"))
        self.assertFalse(r.available())

    def test_a_blocked_call_shows_up_as_a_progress_step(self):
        self.script([{"blocked": "board research guard: the tool Bash is not allowed here"}, {"write_fixture": "complete.toml"}, {"result": "ok"}])
        r, res = self.go()
        self.assertTrue(res["ok"])
        self.assertIn("blocked", [e["step"] for e in r.seen])


class FakeResponse:
    def __init__(self, status=200, body=b"", ctype="text/html", location=None):
        self.status, self.body, self.ctype, self.location = status, body, ctype, location

    def getheader(self, name):
        return {"Content-Type": self.ctype, "Location": self.location, "Content-Length": str(len(self.body))}.get(name)

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]


class FakeConn:
    def close(self):
        pass


class Web:
    """The network below cli/fetch.py `download`: `pages` maps url -> FakeResponse. No socket is opened, every address is "public", and `seen` are the addresses asked for."""

    def __init__(self, case):
        self.pages, self.seen = {}, []
        for name, fake in (("check_url", self.check), ("_get", self.get)):
            p = mock.patch.object(fetch, name, autospec=True, side_effect=fake)              # autospec: a call that the real one would not take fails here too
            p.start()
            case.addCleanup(p.stop)

    def check(self, url, resolve=None):
        if "intranet" in url:
            raise fetch.Refused("cli.fetch.err.internal", host="intranet")
        return "h", 443, ["93.184.216.34"]

    def get(self, url, *a):
        self.seen.append(url)
        return FakeConn(), self.pages.get(url, FakeResponse(404))


class Prefetch(Base):
    PAGE = (b'<a href="/files/sch_v1.2.pdf">schematic</a> <a href=https://files.example.com/res/datasheet.pdf?v=2>ds</a> '
            b'<a href="https://ads.other.org/x.pdf">ad</a> <a href="docs/sch_v1.2.pdf">again</a> <a href="https://wiki.example.com/page2">more</a>')

    def setUp(self):
        super().setUp()
        self.net = Web(self)

    def web(self, **extra):
        pages = {"https://wiki.example.com/start": FakeResponse(body=self.PAGE),
                 "https://wiki.example.com/files/sch_v1.2.pdf": FakeResponse(body=b"%PDF-1.7 schematic", ctype="application/pdf"),
                 "https://files.example.com/res/datasheet.pdf?v=2": FakeResponse(body=b"%PDF-1.4 datasheet", ctype="application/octet-stream"),
                 "https://ads.other.org/x.pdf": FakeResponse(body=b"%PDF-1.4 ad", ctype="application/pdf")}
        pages.update(extra)
        self.net.pages = pages

    def test_it_finds_the_pdfs_a_page_links_to_on_the_same_site_only(self):
        from boardai import prefetch
        self.web()
        got = prefetch.prefetch(["https://wiki.example.com/start"], 4, 1024)
        self.assertEqual([(f, u) for f, u, _ in got], [("sch_v1.2.pdf", "https://wiki.example.com/files/sch_v1.2.pdf"),
                                                      ("datasheet.pdf", "https://files.example.com/res/datasheet.pdf?v=2")])
        self.assertEqual(got[0][2], b"%PDF-1.7 schematic")
        self.assertNotIn("https://ads.other.org/x.pdf", self.net.seen)              # another site is never fetched

    def test_a_start_link_that_is_a_pdf_is_taken_as_it_is_and_the_count_is_capped(self):
        from boardai import prefetch
        self.web()
        got = prefetch.prefetch(["https://files.example.com/res/datasheet.pdf?v=2", "https://wiki.example.com/start"], 2, 1024)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0][1], "https://files.example.com/res/datasheet.pdf?v=2")

    def test_what_cannot_be_fetched_is_skipped_quietly(self):
        from boardai import prefetch
        self.web(**{"https://wiki.example.com/files/sch_v1.2.pdf": FakeResponse(404),
                    "https://files.example.com/res/datasheet.pdf?v=2": FakeResponse(body=b"not a pdf")})
        self.assertEqual(prefetch.prefetch(["https://wiki.example.com/start", "https://intranet.example.com/x"], 4, 1024), [])
        big = {"https://files.example.com/res/datasheet.pdf?v=2": FakeResponse(body=b"%PDF-" + b"x" * 5000, ctype="application/pdf")}
        self.web(**big)
        got = prefetch.prefetch(["https://wiki.example.com/start"], 4, 1024)
        self.assertEqual([f for f, _, _ in got], ["sch_v1.2.pdf"])           # over the size limit: skipped

    def test_redirects_are_followed_with_the_check_each_time(self):
        from boardai import prefetch
        self.net.pages = {"https://a.example.com/x.pdf": FakeResponse(302, location="https://intranet.example.com/x.pdf")}
        self.assertEqual(prefetch.prefetch(["https://a.example.com/x.pdf"], 4, 1024), [])
        self.net.pages = {"https://a.example.com/x.pdf": FakeResponse(302, location="/real.pdf"),
                          "https://a.example.com/real.pdf": FakeResponse(body=b"%PDF-1", ctype="application/pdf")}
        self.assertEqual([u for _, u, _ in prefetch.prefetch(["https://a.example.com/x.pdf"], 4, 1024)], ["https://a.example.com/x.pdf"])

    def test_the_agent_gets_them_in_uploads_with_their_address_and_progress_shows_the_address(self):
        self.script([{"read": "uploads/sch_v1.2.pdf"}, {"write_fixture": "complete.toml"}, {"result": "ok"}])
        fetched = [("sch_v1.2.pdf", "https://wiki.example.com/files/sch_v1.2.pdf", b"%PDF-1.7 schematic")]
        cfg = test_config(max_prefetch=4)
        r = research.Research(cfg, on_event=lambda e: None, workroot=str(self.work_root), keep_work=True, prefetch_fn=lambda urls, n, size: fetched)
        res = run(r.run("ACME", [WIKI]))
        self.assertTrue(res["ok"], res)
        work = Path(res["work"])
        self.assertEqual((work / "uploads" / "sch_v1.2.pdf").read_bytes(), b"%PDF-1.7 schematic")
        prompt_text = json.loads((work / "fake-call-0.json").read_text())["prompt"]
        self.assertIn("uploads/sch_v1.2.pdf  (from https://wiki.example.com/files/sch_v1.2.pdf)", prompt_text)
        self.assertEqual(res["docs"], ["https://wiki.example.com/files/sch_v1.2.pdf"])
        self.assertIn("prefetch", [e["step"] for e in r.events])
        import shutil
        shutil.rmtree(work)

    def test_no_prefetch_when_not_wanted_or_nothing_to_fetch_from(self):
        calls = []
        for cfg, urls in ((test_config(max_prefetch=0), [WIKI]), (test_config(max_prefetch=4), [])):
            self.script(GOOD_CALL)
            r = research.Research(cfg, workroot=str(self.work_root), prefetch_fn=lambda *a: calls.append(a) or [])
            run(r.run("ACME", urls, [("a.txt", b"x")]))
        self.assertEqual(calls, [])


class Inputs(Base):
    def refuse(self, code, name="ACME", urls=(WIKI,), uploads=(), **research_cfg):
        self.script(GOOD_CALL)
        r, res = self.go(name, urls, uploads, cfg=test_config(**research_cfg))
        self.assertEqual((res["ok"], res["code"]), (False, code), res)
        self.assertEqual(sorted(p.name for p in self.mine.glob("*.toml")) if self.mine.exists() else [], [])
        self.assertEqual(list(self.work_root.iterdir()), [])            # nothing was started
        return res

    def test_nothing_to_read(self):
        self.refuse("no_input", name="", urls=())
        self.refuse("no_input", name="ACME", urls=())

    def test_links_are_checked_before_anything_starts(self):
        self.refuse("bad_url", urls=("ftp://example.com/x",))
        self.refuse("bad_url", urls=("not a link",))
        self.refuse("bad_url", urls=("https:///nohost",))
        self.refuse("url_internal", urls=("http://127.0.0.1:8080/",))
        self.refuse("url_internal", urls=("http://192.0.2.1/x", "http://%s/" % ".".join(("10", "0", "0", "5"))))
        self.refuse("url_internal", urls=("http://localhost/x",))
        self.refuse("too_many_urls", urls=("https://example.com/%d" % i for i in range(5)), max_urls=3)

    def test_files(self):
        self.refuse("bad_file_type", uploads=[("run.sh", b"#!/bin/sh")])
        self.refuse("file_too_big", uploads=[("a.pdf", b"x" * 2048)], max_upload_mb=0.001)
        self.refuse("too_many_files", uploads=[("a%d.txt" % i, b"x") for i in range(4)], max_uploads=2)

    def test_file_names_are_made_safe_and_unique(self):
        name, urls, up = research.check_inputs(test_config(), "x", [], [("../../etc/passwd.txt", b"1"), ("../../etc/passwd.txt", b"2"), ("my file (v2).PDF", b"3")])
        self.assertEqual([u[0] for u in up], ["passwd.txt", "_passwd.txt", "my_file_v2_.PDF"])


class Command(Base):
    def test_the_command_has_the_narrowed_tools_and_permissions_of_the_real_agent_config(self):
        cfg = vconfig.load()
        out = self.tmp / "work" / "out" / "draft.toml"
        argv, stdin = research.build_command(cfg, self.tmp / "work", out, ROOT, "the task")
        self.assertEqual((argv[0], stdin), ("claude", "the task"))
        for flag in ("-p", "--restricted", "--strict-mcp-config"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
        tools = argv[argv.index("--tools") + 1].split(",")
        self.assertEqual(sorted(tools), ["Edit", "Glob", "Grep", "Read", "WebFetch", "WebSearch", "Write"])
        self.assertNotIn("Bash", tools)
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertEqual(sorted(settings["permissions"]["allow"]), ["Glob", "Grep", "Read"])      # the rest passes only through the hook
        for t in ("Bash", "Task", "Agent"):
            self.assertIn(t, settings["permissions"]["deny"])
        hook = settings["hooks"]["PreToolUse"][0]
        self.assertEqual(hook["matcher"], "*")
        self.assertEqual(hook["hooks"][0]["command"], "%s %s" % (PY, ROOT / "boardai" / "guard.py"))
        system = argv[argv.index("--append-system-prompt") + 1]
        self.assertIn("out/draft.toml", system)
        for rule in ("Revision first", "A source for every field", "Do not guess", "Contradictions", "Official sources only"):
            self.assertIn(rule, system)
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "5.0")
        self.assertIn("--session-id", build := research.build_command(cfg, self.tmp / "work", out, ROOT, "t", session="abc")[0])
        self.assertIn("--resume", research.build_command(cfg, self.tmp / "work", out, ROOT, "t", session="abc", resume=True)[0])

    def test_an_own_argv_for_research_overrides_the_shared_agent_command(self):
        cfg = vconfig.load()
        cfg["board_research"]["argv"] = ["other-agent", "--model", "{model}"]
        argv, _ = research.build_command(cfg, self.tmp, self.tmp / "o.toml", ROOT, "t")
        self.assertEqual(argv, ["other-agent", "--model", "sonnet"])

    def test_the_example_and_the_kinds_page_are_valid_and_complete(self):
        d, problems = bp.parse_toml(prompt.EXAMPLE)
        self.assertEqual(problems, [])
        self.assertEqual(bp.validate(d), [])
        text, rep = post.finalize(prompt.EXAMPLE, "acme-epaper-2in9")
        self.assertEqual(rep["added_todo"], {})                    # the example follows its own rules
        kinds = prompt.capability_kinds_text()
        for k in ("display.scene", "input.button", "sense.battery", "node.sleep"):
            self.assertIn("`%s`" % k, kinds)
        for k in ("sim.control", "hub.", "ai.llm", "home."):
            self.assertNotIn("`%s" % k, kinds)

    def test_config_has_the_section_and_rejects_nonsense(self):
        cfg = vconfig.load()
        self.assertEqual(cfg["board_research"]["model"], "sonnet")
        self.assertNotIn("Bash", cfg["board_research"]["tools"])
        tmp = self.tmp / "v.toml"
        tmp.write_text('[board_research]\nmax_turns = 0\n')
        with self.assertRaises(vconfig.ConfigError):
            vconfig.load(tmp)
        tmp.write_text('[board_research]\nbogus = 1\n')
        with self.assertRaises(vconfig.ConfigError):
            vconfig.load(tmp)


class Post(Base):
    def test_every_described_field_needs_a_source_or_lands_in_todo(self):
        text, rep = post.finalize(fixture("complete.toml"), "x")
        self.assertEqual((rep["todo"], rep["problems"], rep["revision_uncertain"]), ([], [], False))
        stripped = fixture("complete.toml").replace('[sources."pins.epd.mosi"]\ndoc = "ACME-EPAPER-2IN9-schematic-v1.1.pdf"\nwhere = "page 3, net EPD_MOSI"\nconfidence = "official"\n', "")
        text, rep = post.finalize(stripped, "x")
        self.assertEqual(rep["added_todo"], {"pins.epd.mosi": "no_source"})
        self.assertEqual(tomllib.loads(text)["todo"], ["pins.epd.mosi"])

    def test_platform_limits_need_no_source_but_screen_facts_do(self):
        fields = post.described_fields(tomllib.loads(fixture("complete.toml")))
        self.assertIn("capability[0].spec.width", fields)
        self.assertIn("capability[0].spec.refresh", fields)
        self.assertNotIn("capability[0].spec.max_elements", fields)
        self.assertNotIn("capability[0].spec.font_tiers", fields)

    def test_unknown_confidence_is_to_confirm_inferred_is_not(self):
        t = fixture("complete.toml").replace('where = "page 3, net EPD_MOSI"\nconfidence = "official"', 'where = "page 3"\nconfidence = "unknown"')
        text, rep = post.finalize(t, "x")
        self.assertEqual(rep["added_todo"], {"pins.epd.mosi": "unknown_confidence"})
        text, rep = post.finalize(fixture("complete.toml"), "x")                 # the sleepy field is "inferred": fine
        self.assertNotIn("capability[0].spec.sleepy", rep["todo"])

    def test_revision_rules(self):
        t = fixture("complete.toml").replace('revision = "V1.1"\n', "")
        text, rep = post.finalize(t, "x")
        self.assertEqual((rep["revision"], rep["revision_uncertain"], rep["added_todo"].get("revision")), ("", True, "no_revision"))
        t = fixture("complete.toml").replace('where = "title block, page 1"\nconfidence = "official"', 'where = "guess from the name"\nconfidence = "inferred"')
        text, rep = post.finalize(t, "x")
        self.assertTrue(rep["revision_uncertain"])                              # a revision that was only guessed is not certain
        self.assertNotIn("revision", rep["todo"])
        t = fixture("complete.toml").replace('status   = "draft"', 'status   = "draft"\ntodo = ["revision"]')
        self.assertTrue(post.finalize(t, "x")[1]["revision_uncertain"])        # the agent said it is not sure

    def test_conflicts_are_put_in_todo_and_the_values_stay(self):
        text, rep = post.finalize(fixture("partial.toml"), "x")
        self.assertIn("pins.epd.busy", rep["todo"])
        self.assertEqual(tomllib.loads(text)["pins"]["epd"]["busy"], 13)
        self.assertEqual(rep["problems"], [])

    def test_a_todo_that_spans_lines_with_brackets_and_comments_is_replaced_whole(self):
        t = fixture("complete.toml").replace('status   = "draft"\n', 'status   = "draft"\ntodo = [\n  "capability[0].spec.refresh",   # brackets in a string ]\n  "pins.epd.mosi",\n]  # tail\n')
        t = t.replace('[sources."pins.epd.mosi"]\ndoc = "ACME-EPAPER-2IN9-schematic-v1.1.pdf"\nwhere = "page 3, net EPD_MOSI"\nconfidence = "official"\n', "")
        t = t.replace('[sources."pins.epd.sclk"]', '[sources."pins.epd.sclk_x"]')               # also makes sclk unsourced
        text, rep = post.finalize(t, "x")
        self.assertEqual(rep["problems"], [])
        data = tomllib.loads(text)
        self.assertEqual(data["todo"], ["capability[0].spec.refresh", "pins.epd.mosi", "pins.epd.sclk"])
        self.assertIn("# tail", text)
        self.assertEqual(text.count("todo ="), 1)
        # an array of another key is left alone, and no todo yet means one is added
        self.assertEqual(boardlib.set_top_level("a = [1]\n[t]\ntodo = [2]\n", "todo", "[]"), "a = [1]\ntodo = []\n[t]\ntodo = [2]\n")
        self.assertEqual(boardlib.set_top_level('todo = ["a"]\nx = 1\n', "todo", '["b"]'), 'todo = ["b"]\nx = 1\n')

    def test_a_file_that_cannot_be_edited_is_a_plain_failure(self):
        self.script([{"write_fixture": "complete.toml"}, {"result": "x"}])
        with mock.patch("boardai.post.finalize", side_effect=boardlib.LibraryError("edit_failed", key="todo")):
            r, res = self.go()
        self.assertEqual((res["ok"], res["code"], res["problems"][0]["code"]), (False, "invalid", "unsafe_edit"))
        with mock.patch("boardai.post.finalize", side_effect=RuntimeError("boom in /home/someone")), self.assertLogs("edgeweave.hub", "ERROR") as log:
            r, res = self.go()
        self.assertEqual((res["ok"], res["code"]), (False, "internal"))
        self.assertNotIn("boom", json.dumps(res))                       # a page shows it: a number, and the log has the rest under it
        no = res["params"]["no"]
        self.assertTrue(any(no in x and "boom in /home/someone" in x for x in log.output))
        for lang in ("en", "zh-TW"):
            self.assertIn(no, board_cli.error_text(res, lang))

    def test_a_syntax_error_comes_back_as_a_problem(self):
        text, rep = post.finalize("id = = 1", "x")
        self.assertEqual((rep["parsed"], rep["problems"][0]["code"]), (False, "toml_syntax"))

    def test_the_missing_name_is_taken_from_what_the_user_typed(self):
        t = fixture("complete.toml").replace('name     = "ACME ePaper 2.9"\n', "")
        text, rep = post.finalize(t, "x", name="My board")
        self.assertEqual(tomllib.loads(text)["name"], "My board")

    def test_comments_survive(self):
        t = "# note kept\n" + fixture("complete.toml").replace("mosi = 11", "mosi = 11   # GPIO from page 3")
        text, rep = post.finalize(t, "x")
        self.assertIn("# note kept", text)
        self.assertIn("# GPIO from page 3", text)

    def test_the_render_check_draws_the_test_screen_or_says_why_not(self):
        self.assertEqual(post.render_check(tomllib.loads(fixture("complete.toml")))["status"], "ok")
        self.assertEqual(post.render_check({"capability": [{"id": "b", "kind": "input.button"}]}), {"status": "skipped", "reason": "no_screen"})
        bad = tomllib.loads(fixture("complete.toml"))
        bad["capability"][0]["spec"]["width"] = "wide"
        self.assertEqual(post.render_check(bad)["status"], "failed")
        tiny = tomllib.loads(fixture("complete.toml"))
        tiny["capability"][0]["spec"].update(width=8, height=8)
        self.assertEqual(post.render_check(tiny)["reason"], "does_not_fit")


class Guard(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix="ew-boardguard-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work = self.tmp / "work"
        for d in ("ref", "uploads", "out"):
            (self.work / d).mkdir(parents=True)
        (self.work / "ref" / "board-profile.md").write_text("x")
        (self.tmp / "secret.txt").write_text("s")
        (self.work / "uploads" / "escape").symlink_to(self.tmp / "secret.txt")
        self.out = self.work / "out" / "draft.toml"
        self.g = bguard.ResearchGuard(self.work, self.out)

    def ok(self, tool, **inp):
        self.g.decide(tool, inp)

    def denied(self, tool, **inp):
        with self.assertRaises(bguard.Deny):
            self.g.decide(tool, inp)

    def test_writing_is_only_the_one_output_file(self):
        self.ok("Write", file_path=str(self.out))
        self.ok("Edit", file_path="out/draft.toml")
        self.ok("MultiEdit", file_path=str(self.out))
        for p in ("out/other.toml", "uploads/x.txt", "ref/board-profile.md", str(self.tmp / "x"), "../x", "out/../out/x.toml", "/etc/passwd", "~/x", "", None):
            self.denied("Write", file_path=p)
        (self.work / "out" / "link.toml").symlink_to(self.tmp / "elsewhere.toml")
        self.denied("Write", file_path=str(self.work / "out" / "link.toml"))
        self.denied("NotebookEdit", notebook_path=str(self.out))

    def test_reading_stays_inside_the_work_folder(self):
        self.ok("Read", file_path=str(self.work / "ref" / "board-profile.md"))
        self.ok("Read", file_path="ref/board-profile.md")
        self.ok("Glob", path=str(self.work), pattern="uploads/*.pdf")
        self.ok("Grep", path=str(self.work / "ref"), pattern="busy")
        for p in (str(self.tmp / "secret.txt"), "/etc/passwd", "../secret.txt", str(self.work / "uploads" / "escape"), "~/.ssh/id_rsa"):
            self.denied("Read", file_path=p)
        self.denied("Glob", path=str(self.work), pattern="/etc/*")
        self.denied("Glob", path=str(self.work), pattern="../*")
        self.denied("Grep", path=str(self.tmp), pattern="x")
        (self.work / "uploads" / "secrets.env").write_text("K=1")
        self.denied("Read", file_path=str(self.work / "uploads" / "secrets.env"))

    def test_the_web_is_read_only_and_public_only(self):
        self.ok("WebSearch", query="ACME ePaper schematic")
        self.denied("WebSearch", query="   ")
        self.ok("WebFetch", url="https://93.184.216.34/wiki")
        for u in ("http://127.0.0.1/", "http://%s/x" % ".".join(("10", "1", "2", "3")), "http://%s/" % ".".join(("192", "168", "1", "10")), "http://localhost:8080/", "file:///etc/passwd", "ftp://example.com/x", "", None):
            self.denied("WebFetch", url=u)

    def test_nothing_else_runs(self):
        for tool in ("Bash", "Task", "Agent", "Skill", "mcp__x__y", "WebFetchX", "TodoWrite", ""):
            self.denied(tool, command="ls")

    def test_the_hook_is_fail_closed_and_speaks_claude_code(self):
        def hook(event, env):
            p = subprocess.run([PY, str(ROOT / "boardai" / "guard.py")], input=event, capture_output=True, text=True, env={**os.environ, **env})
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)["hookSpecificOutput"]
        env = {"EW_BOARD_WORK": str(self.work), "EW_BOARD_OUT": str(self.out)}
        ok = hook(json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(self.out), "content": "x"}}), env)
        self.assertEqual((ok["hookEventName"], ok["permissionDecision"]), ("PreToolUse", "allow"))
        no = hook(json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}), env)
        self.assertEqual(no["permissionDecision"], "deny")
        self.assertIn("not allowed", no["permissionDecisionReason"])
        self.assertEqual(hook("not json", env)["permissionDecision"], "deny")
        self.assertEqual(hook(json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(self.out)}}), {})["permissionDecision"], "deny")      # no folders set
        outside = {"EW_BOARD_WORK": str(self.work), "EW_BOARD_OUT": str(self.tmp / "elsewhere.toml")}
        self.assertEqual(hook(json.dumps({"tool_name": "Read", "tool_input": {"file_path": "ref/board-profile.md"}}), outside)["permissionDecision"], "deny")

    def test_the_narrator_only_reports_documents_and_what_is_blocked(self):
        ev = []
        n = research.Narrator(self.work, ev.append)
        use = lambda name, inp: {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": name, "input": inp}]}}
        n.feed(use("WebFetch", {"url": "https://example.com/a"}))
        n.feed(use("WebFetch", {"url": "https://example.com/a"}))
        n.feed(use("Read", {"file_path": str(self.work / "ref" / "board-profile.md")}))      # reading the format is not "reading a document"
        n.feed(use("Read", {"file_path": str(self.work / "uploads" / "sch.pdf")}))
        n.feed(use("WebSearch", {"query": "q" * 300}))
        n.feed({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "board research guard: nope"}]}})
        self.assertEqual([e["step"] for e in ev], ["read", "read", "read", "search", "blocked"])
        self.assertEqual(n.docs, ["https://example.com/a", "sch.pdf"])
        self.assertEqual(len(ev[3]["query"]), 120)


if __name__ == "__main__":
    unittest.main()
