"""The workbench's model library API (workbench/boardapi.py): list, one model, validate, import; English and Traditional Chinese."""
import asyncio
import http.client
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from plugins import library
from tests.test_board_cli import CLEAN, GOOD
from workbench import boardapi
from workbench.core import WorkbenchError
from workbench.httpd import HttpError, Server

DRAFT = '''id = "draft-board"
name = "Draft board"
chip = "none"
revision = "V1.1"
homepage = "https://example.com/draft"
status = "draft"
todo = ["pins.epd.busy"]

[sources."capability[0].spec.label"]
doc = "datasheet.pdf"
where = "page 2"
confidence = "official"

[pins.epd]
cs = 10
[pins.i2c.addr]
tca = 32

[[capability]]
id = "screen"
kind = "display.scene"
  [capability.spec]
  width = 296
  height = 128
  palette = ["white", "black", "red"]
  font_tiers = ["small", "medium", "large"]
  max_elements = 30
  max_mask_bytes = 4736
  refresh = "slow"
  sleepy = false

[[capability]]
id = "boot"
kind = "input.button"
  [capability.spec]
  label = "BOOT"
'''


class Client:
    def __init__(self, port):
        self.port = port

    def _do(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if body is not None:
            h.setdefault("Content-Type", "application/json")
            h.setdefault("X-Weave-Wb", "1")
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data)

    async def get(self, path, headers=None):
        return await asyncio.to_thread(self._do, "GET", path, None, headers)

    async def post(self, path, body, headers=None):
        return await asyncio.to_thread(self._do, "POST", path, body, headers)


class Api(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-wbboards-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.mine = self.tmp / "mine"
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_BOARDS_DIR": str(self.mine)})
        p.start()
        self.addCleanup(p.stop)
        self.srv = Server("127.0.0.1", 0)

        def wrap(fn):
            async def inner(req, *a):
                try:
                    return await fn(req, *a)
                except WorkbenchError as e:
                    raise HttpError(e.status, str(e)) from None
            return inner
        boardapi.mount(None, lambda pat: (lambda fn: self.srv.route("GET", pat)(wrap(fn))),
                       lambda pat: (lambda fn: self.srv.route("POST", pat)(wrap(fn))))
        await self.srv.start()
        self.addAsyncCleanup(self.srv.stop)
        self.c = Client(self.srv.port)

    async def test_list_has_every_builtin_model_and_the_two_entries(self):
        st, d = await self.c.get("/api/models")
        self.assertEqual(st, 200)
        ids = [m["id"] for m in d["models"]]
        self.assertIn("seeed-reterminal-e1002", ids)
        self.assertIn(d["ai_generate"]["available"], (True, False))      # whether the AI program is installed (tests/test_workbench_boardai.py)
        self.assertEqual(d["import_link"], {"available": True})
        self.assertEqual(d["boards_dir"], str(self.mine))
        e = next(m for m in d["models"] if m["id"] == "seeed-reterminal-e1002")
        self.assertEqual((e["origin"], e["status"], e["todo_count"], e["valid"]), ("pack:boards", "verified", 0, True))
        self.assertEqual((e["screen"]["width"], e["screen"]["height"], e["screen"]["colors"], e["screen"]["refresh"]), (800, 480, 6, "slow"))
        self.assertIn("reTerminal", e["source"])

    async def test_import_then_list_and_detail(self):
        st, r = await self.c.post("/api/models/import", {"name": "draft.toml", "text": DRAFT})
        self.assertEqual((st, r["ok"], r["id"], r["status"], r["todo_count"]), (200, True, "draft-board", "draft", 1))
        self.assertEqual(r["message"], "Imported draft-board as a draft.")
        self.assertTrue((self.mine / "draft-board.toml").exists())
        st, d = await self.c.get("/api/models")
        m = next(m for m in d["models"] if m["id"] == "draft-board")
        self.assertEqual((m["origin"], m["status"], m["todo_count"]), ("mine", "draft", 1))
        st, d = await self.c.get("/api/models/draft-board")
        m = d["model"]
        self.assertEqual((st, m["status"], m["origin"], m["revision"], m["editable"], m["valid"]), (200, "draft", "mine", "V1.1", True, True))
        self.assertEqual(m["todo"], ["pins.epd.busy"])
        self.assertEqual(m["sources"], [{"field": "capability[0].spec.label", "doc": "datasheet.pdf", "where": "page 2", "confidence": "official", "note": ""}])
        self.assertEqual([(c["kind"], c["label"]) for c in m["capabilities"]], [("display.scene", "Screen"), ("input.button", "Button")])
        self.assertEqual(m["pins"], [{"group": "epd", "items": [{"name": "cs", "value": 10}]}, {"group": "i2c", "items": [{"name": "addr.tca", "value": 32}]}])
        self.assertEqual(m["screen"]["palette"], ["white", "black", "red"])

    async def test_detail_of_a_builtin_model_and_unknown_id(self):
        st, d = await self.c.get("/api/models/metalio-e-ink4")
        self.assertEqual((st, d["model"]["origin"], d["model"]["editable"], d["model"]["problems"]), (200, "pack:boards", False, []))
        self.assertTrue(any(g["group"] == "epd" for g in d["model"]["pins"]))
        st, d = await self.c.get("/api/models/no-such-model")
        self.assertEqual((st, d["ok"]), (404, False))
        self.assertEqual(d["error"], "There is no model with the id no-such-model.")

    async def test_language_comes_from_the_request(self):
        for headers, path, label, err in (
                ({"X-Weave-Lang": "zh-TW"}, "/api/models/draft-board", "螢幕", "找不到 id 為 nope 的型號。"),
                ({"Accept-Language": "zh-TW,zh;q=0.9"}, "/api/models/draft-board", "螢幕", "找不到 id 為 nope 的型號。"),
                ({}, "/api/models/draft-board?lang=zh-TW", "螢幕", "找不到 id 為 nope 的型號。"),
                ({"Accept-Language": "fr"}, "/api/models/draft-board", "Screen", "There is no model with the id nope.")):
            await self.c.post("/api/models/import", {"text": DRAFT, "force": True})
            st, d = await self.c.get(path, headers)
            self.assertEqual(d["model"]["capabilities"][0]["label"], label, (headers, path))
            st, d = await self.c.get("/api/models/nope" + ("?lang=zh-TW" if "?lang" in path else ""), headers)
            self.assertEqual(d["error"], err)

    async def test_import_refusals_are_400_with_plain_sentences_per_field(self):
        bad = DRAFT.replace('chip = "none"\n', "").replace('kind = "input.button"', 'kind = "input.buton"')
        st, r = await self.c.post("/api/models/import", {"name": "x.toml", "text": bad})
        self.assertEqual((st, r["ok"], r["code"]), (400, False, "invalid"))
        self.assertEqual(r["error"], "This model file has problems, so it was not saved.")
        self.assertEqual([(p["path"], p["code"]) for p in r["problems"]], [("chip", "required"), ("capability[1].kind", "unknown_kind")])
        self.assertEqual(r["problems"][0]["reason"], "This required field is missing.")
        self.assertFalse(self.mine.exists())
        st, r = await self.c.post("/api/models/import", {"text": bad}, {"X-Weave-Lang": "zh-TW"})
        self.assertEqual(r["error"], "這個型號檔有問題，所以沒有存。")
        self.assertEqual(r["problems"][0]["reason"], "缺少必填欄位。")
        st, r = await self.c.post("/api/models/import", {"text": "id = "})
        self.assertEqual((st, r["problems"][0]["code"]), (400, "toml_syntax"))

    async def test_verified_is_never_trusted_over_the_api_and_duplicates_need_force(self):
        text = CLEAN                                       # valid, says verified, nothing to confirm
        st, r = await self.c.post("/api/models/import", {"text": text})
        self.assertEqual((st, r["status"]), (200, "draft"))
        st, r = await self.c.post("/api/models/import", {"text": text})
        self.assertEqual((st, r["code"]), (409, "exists"))
        st, r = await self.c.post("/api/models/import", {"text": text, "force": True})
        self.assertEqual((st, r["replaced"]), (200, True))
        st, r = await self.c.post("/api/models/import", {"text": CLEAN.replace("my-test-board", "sim-mono-128x64")})
        self.assertEqual((st, r["code"]), (409, "id_taken"))

    async def test_empty_and_too_big_bodies(self):
        st, r = await self.c.post("/api/models/import", {"name": "a"})
        self.assertEqual((st, r["code"]), (400, "no_text"))
        st, r = await self.c.post("/api/models/import", {"text": "# " + "x" * 300000})
        self.assertEqual((st, r["code"]), (400, "too_big"))

    async def test_others_are_answered_while_a_long_file_is_read(self):
        """The longest file that is taken costs about a second of the processor: not one of the loop that serves everybody. Two imports go one after the other."""
        real, inside, most, go_on = library.import_text, [], [], threading.Event()

        def slow(*a):
            inside.append(1)
            most.append(len(inside))
            self.assertTrue(go_on.wait(20))
            inside.pop()
            return real(*a)
        with mock.patch.object(library, "import_text", slow):
            both = [asyncio.create_task(self.c.post("/api/models/import", {"text": CLEAN})) for _ in range(2)]
            while not inside:
                await asyncio.sleep(0.01)
            st, r = await asyncio.wait_for(self.c.get("/api/models"), 5)
            self.assertEqual(st, 200)
            go_on.set()
            got = sorted([(st, r.get("code")) for st, r in await asyncio.gather(*both)], key=str)
        self.assertEqual(got, [(200, None), (409, "exists")])
        self.assertEqual(max(most), 1)

    async def test_validate_does_not_write_anything(self):
        st, r = await self.c.post("/api/models/validate", {"text": GOOD})
        self.assertEqual((st, r["ok"]), (200, False))
        self.assertEqual([p["code"] for p in r["problems"]], ["verified_with_todo"])
        st, r = await self.c.post("/api/models/validate", {"text": DRAFT})
        self.assertEqual((r["ok"], r["id"], r["status"], r["todo_count"]), (True, "draft-board", "draft", 1))
        self.assertFalse(self.mine.exists())

    async def test_posts_need_the_workbench_header(self):
        def raw():
            c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
            c.request("POST", "/api/models/import", body=json.dumps({"text": DRAFT}), headers={"Content-Type": "application/json"})
            return c.getresponse().status
        self.assertEqual(await asyncio.to_thread(raw), 403)
        self.assertFalse(self.mine.exists())


class FrontEndFiles(unittest.TestCase):
    """boards.js uses only keys that exist, in both languages (no hard-coded words)."""

    def test_every_key_used_by_boards_js_is_in_both_catalogs(self):
        import re
        import i18n
        from tests.support import ROOT
        js = (ROOT / "workbench" / "static" / "boards.js").read_text(encoding="utf-8")
        keys = {k for k in re.findall(r"""T\(\s*'([a-z][\w.]*)'""", js) if not k.endswith(".")}     # board.origin. etc. are built at run time (below)
        self.assertGreater(len(keys), 40)
        for lang in i18n.LANGS:
            cat = i18n.catalog(lang)
            for k in keys:
                self.assertIn(k, cat, (lang, k))
        # dynamic keys: board.origin.<origin>, board.status.<status>, board.conf.<confidence>, board.screen.slow/fast
        for lang in i18n.LANGS:
            for k in ("board.origin.builtin", "board.origin.pack", "board.origin.mine", "board.status.draft", "board.status.verified", "board.conf.official",
                      "board.conf.tested", "board.conf.inferred", "board.conf.unknown", "board.screen.slow", "board.screen.fast"):
                self.assertIn(k, i18n.catalog(lang), k)
        self.assertEqual(re.findall(r"[一-鿿]", js), [])                 # no Chinese words in the script

    def test_python_keys_exist(self):
        import re
        import i18n
        from tests.support import ROOT
        for f in ("deps/edgeweave-sdk/contract/boardlib.py", "cli/modelfetch.py", "workbench/boardapi.py", "workbench/boardjobs.py", "cli/boards.py"):
            src = (ROOT / f).read_text(encoding="utf-8")
            for k in {k for k in re.findall(r"""\b_?t\(\s*"([a-z][\w.]*)\"""", src) if not k.endswith(".")}:
                for lang in i18n.LANGS:
                    self.assertIn(k, i18n.catalog(lang), (f, k))
        for lang in i18n.LANGS:                                                  # LibraryError codes -> board.err.*
            src = "".join((ROOT / f).read_text(encoding="utf-8") for f in ("deps/edgeweave-sdk/contract/boardlib.py", "cli/modelfetch.py", "cli/boards.py", "workbench/boardapi.py"))
            for code in set(re.findall(r'LibraryError\("(\w+)"', src)):
                self.assertIn("board.err." + code, i18n.catalog(lang), (lang, code))
            for code in ("no_text", "link_not_ready"):
                self.assertIn("board.err." + code, i18n.catalog(lang))


if __name__ == "__main__":
    unittest.main()
