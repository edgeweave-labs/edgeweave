"""The device's installer (firmware/ew_system/install.c) on the simulated device: a package arrives as the Hub sends it (begin, chunk, commit), is verified, put in place on the SD card or in the
internal storage, kept as `.prev` when replaced, rolled back, removed. The Hub's side of the same conversation is tests/test_app_install.py."""
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from hub import apppack
from runtime import app_manifest
from tests.support import ROOT
from tests.support_apps import make_app, place, push
from tests.support_sys import SysHost

SD, INTERNAL, BUILTIN = 1, 2, 0


def listing(h):
    return {a["id"]: a for a in [e for e in h.cmd("apps") if e["event"] == "apps"][0]["apps"]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ew-inst-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def pkg(self, app_id="notes", version="1.0", rev="r1", **kw):
        return apppack.pack(make_app(self.tmp / "src", app_id, version, **kw), rev)

    def host(self, **kw):
        kw.setdefault("shots", True)
        kw.setdefault("sd", True)
        kw.setdefault("internal", True)
        h = SysHost(**kw)
        self.addCleanup(h.close)
        h.cmd("start")
        return h


class Install(Base):
    def test_a_package_is_verified_put_in_place_and_runs(self):
        h = self.host()
        b, c, st = push(h, self.pkg(label="INSTALLED"), "notes", rev="r1")
        self.assertEqual((b["ok"], b["store"], b["fallback"]), (True, "sd", False))
        self.assertEqual((c["ok"], st["state"], st["op"], st["id"], st["store"]), (True, "done", "install", "notes", "sd"))
        a = listing(h)["notes"]
        self.assertEqual((a["src"], a["version"], a["rev"], a["prev"]), (SD, "1.0", "r1", 0))
        self.assertTrue((h.sd_dir / "apps" / "notes" / "app.cbor").is_file())
        self.assertFalse((h.sd_dir / "apps" / "notes.new").exists())                    # the staging folder is gone
        h.cmd("launch notes")
        self.assertTrue(h.log_has("hello notes v1.0 from sd INSTALLED"), h.logs)

    def test_the_default_target_is_the_sd_card_and_internal_can_be_asked_for(self):
        h = self.host()
        push(h, self.pkg("a"), "a", "r1", target="internal")
        push(h, self.pkg("b"), "b", "r1")
        apps = listing(h)
        self.assertEqual((apps["a"]["src"], apps["b"]["src"]), (INTERNAL, SD))

    def test_without_the_sd_card_the_install_falls_back_to_the_internal_storage_and_says_so(self):
        h = self.host()
        h.cmd("sd off")
        b, c, st = push(h, self.pkg(), "notes", "r1", target="sd")
        self.assertEqual((b["ok"], b["store"], b["fallback"]), (True, "internal", True))
        self.assertEqual(st["state"], "done")
        self.assertEqual(listing(h)["notes"]["src"], INTERNAL)
        self.assertTrue((h.internal_dir / "apps" / "notes" / "main.lua").is_file())

    def test_asking_for_internal_never_falls_back_to_the_card(self):
        h = SysHost(shots=True, sd=True)                                               # a device with no internal storage in this simulation
        self.addCleanup(h.close)
        h.cmd("start")
        b = h.install_call("begin", {"id": "x", "target": "internal", "files": [{"p": "app.cbor", "n": 1, "h": "0" * 64}, {"p": "main.lua", "n": 1, "h": "0" * 64}]})
        self.assertFalse(b["ok"])
        self.assertTrue(b["error"].startswith("no_storage"))

    def test_an_app_lives_in_one_place_only(self):
        h = self.host()
        push(h, self.pkg(version="1.0"), "notes", "r1", target="sd")
        push(h, self.pkg(version="1.1", rev="r2"), "notes", "r2", target="internal")
        self.assertEqual(listing(h)["notes"]["src"], INTERNAL)
        self.assertFalse((h.sd_dir / "apps" / "notes").exists())
        self.assertFalse((h.sd_dir / "apps" / "notes.prev").exists())

    def test_update_keeps_the_previous_version_and_rollback_swaps_back_and_forth(self):
        h = self.host()
        push(h, self.pkg(version="1.0", rev="r1", label="ONE"), "notes", "r1")
        _, _, st = push(h, self.pkg(version="2.0", rev="r2", label="TWO"), "notes", "r2")
        self.assertEqual(st["state"], "done")
        a = listing(h)["notes"]
        self.assertEqual((a["version"], a["rev"], a["prev"]), ("2.0", "r2", 1))
        self.assertTrue((h.sd_dir / "apps" / "notes.prev" / "app.cbor").is_file())
        r = h.install_call("rollback", {"id": "notes"})
        h.step(10)
        st = h.install_call("status")
        self.assertEqual((r["ok"], st["state"], st["op"]), (True, "done", "rollback"))
        a = listing(h)["notes"]
        self.assertEqual((a["version"], a["rev"], a["prev"]), ("1.0", "r1", 1))
        h.cmd("launch notes")
        self.assertTrue(h.log_has("hello notes v1.0 from sd ONE"), h.logs)
        h.install_call("rollback", {"id": "notes"})                                    # and forward again
        h.step(10)
        self.assertEqual(listing(h)["notes"]["rev"], "r2")
        self.assertFalse((h.sd_dir / "apps" / "notes.swap").exists())

    def test_rollback_without_a_previous_version_is_refused(self):
        h = self.host()
        push(h, self.pkg(), "notes", "r1")
        r = h.install_call("rollback", {"id": "notes"})
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"].startswith("no_previous"))

    def test_remove_deletes_both_copies_and_the_apps_data(self):
        h = self.host()
        push(h, self.pkg(version="1.0"), "notes", "r1")
        push(h, self.pkg(version="1.1", rev="r2"), "notes", "r2")
        r = h.install_call("remove", {"id": "notes"})
        h.step(10)
        st = h.install_call("status")
        self.assertEqual((r["ok"], st["state"], st["op"]), (True, "done", "remove"))
        self.assertNotIn("notes", listing(h))
        self.assertEqual(sorted(p.name for p in (h.sd_dir / "apps").iterdir()), [])

    def test_a_built_in_app_cannot_be_removed_but_removing_its_replacement_brings_it_back(self):
        h = self.host()
        r = h.install_call("remove", {"id": "about"})
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"].startswith("system"))
        push(h, self.pkg("about", version="1.0"), "about", "r1")
        self.assertEqual(listing(h)["about"]["src"], SD)
        h.install_call("remove", {"id": "about"})
        h.step(10)
        self.assertEqual(listing(h)["about"]["src"], BUILTIN)

    def test_updating_the_running_app_sends_the_device_home(self):
        h = self.host()
        push(h, self.pkg(version="1.0"), "notes", "r1")
        h.cmd("launch notes")
        self.assertEqual(h.info()["fg_id"], "notes")
        push(h, self.pkg(version="1.1", rev="r2"), "notes", "r2")
        self.assertEqual(h.info()["fg_id"], "home")
        self.assertEqual(h.info()["failures"], 0)

    def test_the_device_says_what_happened_with_a_notification(self):
        h = self.host()
        before = h.info()["notify_unread"]
        push(h, self.pkg(), "notes", "r1")
        self.assertEqual(h.info()["notify_unread"], before + 1)
        push(h, self.pkg(version="1.1", rev="r2"), "notes", "r2")
        h.install_call("rollback", {"id": "notes"})
        h.step(10)
        h.install_call("remove", {"id": "notes"})
        h.step(10)
        self.assertEqual(h.info()["notify_unread"], before + 4)

    def test_chosen_permissions_are_applied_so_the_app_does_not_ask(self):
        brief = apppack.pack(ROOT / "examples" / "metalio-brief", "r1")
        h = SysHost("--net", shots=True, sd=True, kv=True)
        self.addCleanup(h.close)
        h.cmd("start")
        h.cmd("http_set http://example.org/brief.txt 200 one\\ntwo")
        push(h, brief, "metalio-brief", "r1", perms={"net": "auto", "notify": "auto"})
        h.cmd("launch metalio-brief")
        self.assertEqual(h.info()["fg_id"], "metalio-brief")                            # the question page did not come up
        h2 = SysHost("--net", shots=True, sd=True, kv=True)
        self.addCleanup(h2.close)
        h2.cmd("start")
        push(h2, brief, "metalio-brief", "r1")
        h2.cmd("launch metalio-brief")
        self.assertEqual(h2.info()["fg_id"], "ask")                                     # by default it asks

    def test_list_pages_through_every_app_including_the_built_in_ones(self):
        h = self.host()
        for i in range(4):
            push(h, self.pkg("app%d" % i, rev="r"), "app%d" % i, "r")
        seen, offset = [], 0
        while True:
            r = h.install_call("list", {"offset": offset})
            seen += r["apps"]
            offset += len(r["apps"])
            if not r["apps"] or offset >= r["total"]:
                break
        self.assertEqual(len(seen), r["total"])
        by = {a["id"]: a for a in seen}
        self.assertEqual((by["app0"]["store"], by["app0"]["rev"]), ("sd", "r"))
        self.assertEqual((by["home"]["store"], by["home"]["system"]), ("builtin", True))
        self.assertTrue(r["sd"])
        self.assertLessEqual(len(h.install_call("list", {"offset": 0})["apps"]), 5)


class Refusals(Base):
    def test_a_damaged_transfer_is_caught_by_the_hash_and_nothing_changes(self):
        h = self.host()
        push(h, self.pkg(version="1.0", label="GOOD"), "notes", "r1")

        def flip(off, data):
            return bytes([data[0] ^ 1]) + data[1:] if off == 0 else data
        _, r, st = push(h, self.pkg(version="2.0", rev="r2"), "notes", "r2", tamper=flip)
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"].startswith("bad_sha"), r)
        self.assertEqual(st["state"], "failed")
        a = listing(h)["notes"]
        self.assertEqual((a["version"], a["prev"]), ("1.0", 0))
        self.assertFalse((h.sd_dir / "apps" / "notes.new").exists())
        h.cmd("launch notes")
        self.assertTrue(h.log_has("GOOD"), h.logs)

    def test_a_bad_file_in_the_middle_stops_there(self):
        h = self.host()
        files = self.pkg(version="2.0", rev="r2")

        def flip(off, data):
            return data[:-1] + bytes([data[-1] ^ 1]) if off + len(data) >= sum(len(v) for v in files.values()) else data
        _, r, st = push(h, files, "notes", "r2", tamper=flip)
        self.assertFalse(r["ok"])
        self.assertEqual(st["state"], "failed")
        self.assertNotIn("notes", listing(h))

    def test_begin_refuses_what_it_cannot_install(self):
        h = self.host()
        sha = "0" * 64
        ok = [{"p": "app.cbor", "n": 4, "h": sha}, {"p": "main.lua", "n": 4, "h": sha}]
        cases = {
            "no main.lua": {"id": "x", "files": [ok[0]]},
            "bad id": {"id": "../x", "files": ok},
            "id too long": {"id": "a" * 28, "files": ok},
            "path goes up": {"id": "x", "files": ok + [{"p": "../evil.lua", "n": 1, "h": sha}]},
            "absolute path": {"id": "x", "files": ok + [{"p": "/evil.lua", "n": 1, "h": sha}]},
            "hidden file": {"id": "x", "files": ok + [{"p": ".git/config", "n": 1, "h": sha}]},
            "too deep": {"id": "x", "files": ok + [{"p": "a/b/c/d.lua", "n": 1, "h": sha}]},
            "same file twice": {"id": "x", "files": ok + [ok[1]]},
            "bad hash": {"id": "x", "files": [ok[0], {"p": "main.lua", "n": 4, "h": "zz"}]},
            "too large": {"id": "x", "files": [ok[0], {"p": "main.lua", "n": 2000000, "h": sha}]},
            "bad target": {"id": "x", "target": "cloud", "files": ok},
        }
        for name, args in cases.items():
            r = h.install_call("begin", args)
            self.assertFalse(r["ok"], name)
            self.assertTrue(r["error"].startswith(("bad_args", "too_large")), (name, r))
        self.assertEqual(h.install_call("status")["state"], "idle", "a refused begin leaves no state")
        self.assertEqual(sorted(p.name for p in (h.sd_dir / "apps").iterdir()), [])

    def test_the_stream_must_be_in_order_and_complete(self):
        h = self.host()
        files = self.pkg()
        listing_ = [{"p": p, "n": len(d), "h": app_manifest.sha256_hex(d)} for p, d in files.items()]
        self.assertTrue(h.install_call("begin", {"id": "notes", "files": listing_})["ok"])
        self.assertFalse(h.install_call("chunk", {"offset": 5, "data": b"abc"})["ok"])          # not where the device is
        r = h.install_call("commit")
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"].startswith("incomplete"))
        h.install_call("abort")
        self.assertEqual(h.install_call("status")["state"], "idle")
        self.assertFalse((h.sd_dir / "apps" / "notes.new").exists())
        self.assertFalse(h.install_call("chunk", {"offset": 0, "data": b"abc"})["ok"])          # nothing in progress

    def test_a_manifest_that_does_not_match_what_was_sent_is_refused(self):
        h = self.host()
        files = self.pkg(rev="r1")
        lying = [{"p": p, "n": len(d), "h": app_manifest.sha256_hex(d)} for p, d in files.items()]
        lying[2] = dict(lying[2], h="1" * 64)                                                       # the sender claims another hash than the manifest lists: the stream cannot match both
        _, r, st = push(h, files, "notes", "r1", listed=lying)
        self.assertFalse(r["ok"])
        self.assertEqual(st["state"], "failed")
        wrong_id = apppack.pack(make_app(self.tmp / "src2", "other", "1.0"), "r1")
        _, c, st = push(h, wrong_id, "notes", "r1")                                                # a package for another app
        self.assertFalse(c["ok"])
        self.assertTrue(c["error"].startswith("bad_manifest"), c)
        _, c, st = push(h, files, "notes", "r-other")                                              # the request names another revision than the manifest
        self.assertFalse(c["ok"])
        self.assertIn("revision", c["error"])
        extra = dict(files, **{"extra.lua": b"return 1\n"})                                        # a file the manifest does not list
        _, c, st = push(h, extra, "notes", "r1")
        self.assertFalse(c["ok"])
        self.assertNotIn("notes", listing(h))

    def test_a_package_that_is_not_an_app_manifest_is_refused(self):
        h = self.host()
        files = {"app.cbor": b"\xff\xfe nope", "main.lua": b"print(1)\n"}
        _, c, st = push(h, files, "notes", "")
        self.assertFalse(c["ok"])
        self.assertNotIn("notes", listing(h))

    def test_a_second_install_waits_but_a_stalled_one_is_dropped(self):
        h = self.host()
        files = self.pkg()
        lst = [{"p": p, "n": len(d), "h": app_manifest.sha256_hex(d)} for p, d in files.items()]
        self.assertTrue(h.install_call("begin", {"id": "notes", "files": lst})["ok"])
        r = h.install_call("begin", {"id": "other", "files": lst})
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"].startswith("busy"))
        h.step(61000)                                                                              # nothing arrived for a minute
        self.assertTrue(h.install_call("begin", {"id": "other", "files": lst})["ok"])
        self.assertFalse((h.sd_dir / "apps" / "notes.new").exists())

    def test_unknown_methods_are_not_supported_and_remove_of_nothing_is_an_error(self):
        h = self.host()
        self.assertIsNone(h.install_call("format"))
        r = h.install_call("remove", {"id": "ghost"})
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"].startswith("not_installed"))


class Recovery(Base):
    """A power cut in the middle of an install or a rollback leaves a folder behind; the next boot puts things right."""

    def test_unfinished_staging_folders_are_removed(self):
        h = self.host(kv=True)
        (h.sd_dir / "apps" / "half.new").mkdir()
        (h.sd_dir / "apps" / "half.new" / "main.lua").write_text("x", encoding="utf-8")
        h.reboot()
        self.assertFalse((h.sd_dir / "apps" / "half.new").exists())

    def test_a_cut_between_the_two_renames_of_an_install_is_finished_or_undone(self):
        h = self.host(kv=True)
        push(h, self.pkg(version="1.0", rev="r1"), "notes", "r1")
        apps = h.sd_dir / "apps"
        # the old version moved aside, the new one complete in .new, then the power went: the install is finished at the next boot
        (apps / "notes").rename(apps / "notes.prev")
        place(h.sd_dir, make_app(self.tmp / "src3", "notes", "2.0"), rev="r2", name="notes.new")
        h.reboot()
        a = listing(h)["notes"]
        self.assertEqual((a["version"], a["prev"]), ("2.0", 1))
        # the old version moved aside and the new one incomplete (no manifest): the old one comes back
        shutil.rmtree(apps / "notes")
        (apps / "notes.new").mkdir()
        h.reboot()
        a = listing(h)["notes"]
        self.assertEqual((a["version"], a["prev"]), ("1.0", 0))
        self.assertFalse((apps / "notes.new").exists())

    def test_a_cut_in_the_middle_of_a_rollback_loses_nothing(self):
        h = self.host(kv=True)
        push(h, self.pkg(version="1.0", rev="r1"), "notes", "r1")
        push(h, self.pkg(version="2.0", rev="r2"), "notes", "r2")
        apps = h.sd_dir / "apps"
        (apps / "notes").rename(apps / "notes.swap")                                               # after the first rename of the rollback
        h.reboot()
        self.assertEqual((listing(h)["notes"]["version"], listing(h)["notes"]["prev"]), ("2.0", 1))
        (apps / "notes").rename(apps / "notes.swap")                                               # after the second one
        (apps / "notes.prev").rename(apps / "notes")
        h.reboot()
        a = listing(h)["notes"]
        self.assertEqual((a["version"], a["prev"]), ("1.0", 1))
        self.assertFalse((apps / "notes.swap").exists())


class Numbers(unittest.TestCase):
    def test_the_package_limits_are_the_same_on_both_sides(self):
        text = (ROOT / "firmware" / "ew_system" / "ew_sys_priv.h").read_text(encoding="utf-8")
        files = int(re.search(r"#define EW_INST_MAX_FILES (\d+)u", text).group(1))
        size = int(re.search(r"#define EW_INST_MAX_BYTES (\d+)u", text).group(1))
        self.assertEqual((files, size), (app_manifest.FILES_MAX, app_manifest.PACKAGE_MAX))
        self.assertEqual(int(re.search(r"#define EW_MANIFEST_MAX (\d+)u", text).group(1)), app_manifest.MANIFEST_MAX)
        self.assertEqual(int(re.search(r"#define EW_APP_ID_MAX (\d+)", text).group(1)) - 1, app_manifest.APP_ID_MAX)


if __name__ == "__main__":
    unittest.main()
