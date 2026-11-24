"""Apps from the SD card and the internal storage (APP-1, SPEC-METALIO 4.1-8): the device's system layer (firmware/ew_system/appcat.c) on the simulated device
(build/fw/edgeweave-sys-host with --sd and --internal folders). The packages are written by the Hub's packer (hub/apppack.py), the one writer of app.cbor."""
import shutil
import tempfile
import unittest
from pathlib import Path

from contract import cbor
from hub import apppack
from runtime import app_manifest
from tests.support import ROOT
from tests.support_apps import make_app, place
from tests.support_sys import SysHost

SD, INTERNAL, BUILTIN = 1, 2, 0


def listing(h):
    return {a["id"]: a for a in [e for e in h.cmd("apps") if e["event"] == "apps"][0]["apps"]}


class Source(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ew-sdapps-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def app(self, app_id, version="1.0", **kw):
        return make_app(self.tmp / "src", app_id, version, **kw)


class LoadFromStorage(Source):
    def test_an_app_on_the_sd_card_is_listed_launched_and_runs_its_own_files(self):
        with SysHost(shots=True, sd=True) as h:
            place(h.sd_dir, self.app("notes", "1.2", label="FROM-SD"), rev="abc123")
            h.cmd("start")
            a = listing(h)["notes"]
            self.assertEqual((a["src"], a["version"], a["rev"], a["system"]), (SD, "1.2", "abc123", 0))
            h.cmd("launch notes")
            self.assertEqual(h.info()["fg_id"], "notes")
            self.assertTrue(h.log_has("hello notes v1.2 from sd FROM-SD"), h.logs)       # main.lua and the required util.lua were read from the card

    def test_an_app_in_the_internal_storage_is_loaded_the_same_way(self):
        with SysHost(shots=True, internal=True) as h:
            place(h.internal_dir, self.app("notes", "1.0", label="INSIDE"))
            h.cmd("start")
            self.assertEqual(listing(h)["notes"]["src"], INTERNAL)
            h.cmd("launch notes")
            self.assertTrue(h.log_has("hello notes v1.0 from internal INSIDE"), h.logs)

    def test_without_any_storage_the_device_boots_as_before(self):
        with SysHost(shots=True) as h:
            h.cmd("start")
            self.assertEqual(h.info()["fg_id"], "home")
            self.assertEqual({a["src"] for a in listing(h).values()}, {BUILTIN})

    def test_a_missing_sd_card_is_not_an_error(self):
        with SysHost(shots=True, sd=True, internal=True) as h:
            h.cmd("sd off")
            h.cmd("start")
            self.assertEqual(h.info()["fg_id"], "home")
            self.assertEqual(h.info()["failures"], 0)

    def test_folders_that_are_not_app_ids_and_broken_packages_are_skipped(self):
        with SysHost(shots=True, sd=True) as h:
            good = place(h.sd_dir, self.app("good"))
            (h.sd_dir / "apps" / "staging.new").mkdir()                                    # an install cut short (the boot cleans it up, see test_install_device): not an app
            (h.sd_dir / "apps" / "staging.new" / "main.lua").write_text("x", encoding="utf-8")
            place(h.sd_dir, self.app("old"), name="old.prev")
            bad = h.sd_dir / "apps" / "broken"
            bad.mkdir()
            (bad / "app.cbor").write_bytes(b"\xff\xfe not cbor")
            mismatch = place(h.sd_dir, self.app("other"), name="renamed")                  # the manifest says `other`, the folder says `renamed`
            (h.sd_dir / "apps" / "empty").mkdir()
            h.cmd("start")
            ids = set(listing(h))
            self.assertIn("good", ids)
            for x in ("staging", "old", "broken", "other", "renamed", "empty"):
                self.assertNotIn(x, ids)
            self.assertEqual(h.info()["fg_id"], "home")
            self.assertTrue(h.log_has("app broken"), h.logs)
            self.assertTrue(h.log_has("the manifest says other"), h.logs)
            self.assertTrue(good.exists() and mismatch.exists())

    def test_an_installed_app_is_never_a_system_app(self):
        a = apppack.load_app_dict(self.app("sneaky"))
        a["system"] = True                                                                 # a hand-made manifest that claims the system flag
        files = {"main.lua": b"print('x')\n", "util.lua": b"return {}\n"}
        with SysHost(shots=True, sd=True) as h:
            d = h.sd_dir / "apps" / "sneaky"
            d.mkdir()
            (d / "app.cbor").write_bytes(app_manifest.manifest(a, files))
            for p, data in files.items():
                (d / p).write_bytes(data)
            h.cmd("start")
            self.assertEqual(listing(h)["sneaky"]["system"], 0)


class Precedence(Source):
    """The same id in two places: one wins. Versions compare as dotted numbers."""

    def winner(self, builtin_id=None, sd=None, internal=None):
        with SysHost(shots=True, sd=True, internal=True) as h:
            for store, spec in ((h.sd_dir, sd), (h.internal_dir, internal)):
                if spec:
                    place(store, self.app(spec[0] if isinstance(spec, tuple) else "notes", spec[1] if isinstance(spec, tuple) else spec))
            h.cmd("start")
            return listing(h)

    def test_the_newer_version_wins_between_the_sd_card_and_the_internal_storage(self):
        a = self.winner(sd="1.9", internal="1.10")["notes"]
        self.assertEqual((a["src"], a["version"]), (INTERNAL, "1.10"))                      # 1.10 is newer than 1.9
        a = self.winner(sd="2.0", internal="1.5")["notes"]
        self.assertEqual((a["src"], a["version"]), (SD, "2.0"))

    def test_on_a_tie_the_sd_card_wins(self):
        a = self.winner(sd="1.0", internal="1.0")["notes"]
        self.assertEqual(a["src"], SD)

    def test_a_newer_version_on_the_card_replaces_a_built_in_app(self):
        with SysHost(shots=True, sd=True) as h:
            place(h.sd_dir, self.app("about", "1.0", label="NEW-ABOUT"))
            h.cmd("start")
            a = listing(h)["about"]
            self.assertEqual((a["src"], a["system"]), (SD, 0))                              # the replacement is an ordinary app
            h.cmd("launch about")
            self.assertTrue(h.log_has("hello about v1.0 from sd NEW-ABOUT"), h.logs)

    def test_an_equal_or_older_copy_does_not_replace_a_built_in_app(self):
        with SysHost(shots=True, sd=True) as h:
            place(h.sd_dir, self.app("about", "0"))                                         # the built-in has no version: 0 is not newer
            h.cmd("start")
            self.assertEqual(listing(h)["about"]["src"], BUILTIN)


class StorageChanges(Source):
    def test_pulling_the_card_removes_its_apps_and_sends_the_running_one_home(self):
        with SysHost(shots=True, sd=True) as h:
            place(h.sd_dir, self.app("notes"))
            h.cmd("start")
            h.cmd("launch notes")
            self.assertEqual(h.info()["fg_id"], "notes")
            h.cmd("sd off")
            h.cmd("storage_changed")
            self.assertNotIn("notes", listing(h))
            self.assertEqual(h.info()["fg_id"], "home")
            self.assertEqual(h.info()["failures"], 0)

    def test_putting_the_card_back_brings_the_apps_back(self):
        with SysHost(shots=True, sd=True) as h:
            place(h.sd_dir, self.app("notes"))
            h.cmd("sd off")
            h.cmd("start")
            self.assertNotIn("notes", listing(h))
            h.cmd("sd on")
            h.cmd("storage_changed")
            self.assertIn("notes", listing(h))

    def test_a_rescan_that_changes_nothing_keeps_the_running_app(self):
        with SysHost(shots=True, sd=True) as h:
            place(h.sd_dir, self.app("notes"))
            h.cmd("start")
            h.cmd("launch notes")
            launches = h.info()["launches"]
            h.cmd("storage_changed")
            self.assertEqual((h.info()["fg_id"], h.info()["launches"]), ("notes", launches))

    def test_a_running_app_whose_files_changed_goes_home(self):
        with SysHost(shots=True, sd=True) as h:
            place(h.sd_dir, self.app("notes", "1.0"))
            h.cmd("start")
            h.cmd("launch notes")
            shutil.rmtree(h.sd_dir / "apps" / "notes")
            place(h.sd_dir, self.app("notes", "1.1"))
            h.cmd("storage_changed")
            self.assertEqual(h.info()["fg_id"], "home")
            self.assertEqual(listing(h)["notes"]["version"], "1.1")

    def test_the_catalogue_survives_a_reboot(self):
        with SysHost(shots=True, sd=True, kv=True) as h:
            place(h.sd_dir, self.app("notes"))
            h.cmd("start")
            h.reboot()
            self.assertIn("notes", listing(h))


class Manifest(unittest.TestCase):
    def test_weave_app_pack_writes_the_folder_the_device_reads(self):
        import subprocess
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            r = subprocess.run([str(ROOT / "bin" / "weave"), "app", "pack", str(ROOT / "examples" / "metalio-brief"), "--to", d, "--rev", "r9"],
                               capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "HOME": d})
            self.assertEqual(r.returncode, 0, r.stderr)
            files = sorted(p.name for p in (Path(d) / "apps" / "metalio-brief").iterdir())
            self.assertEqual(files, ["app.cbor", "app.toml", "icon.png", "main.lua"])
            self.assertEqual(cbor.loads((Path(d) / "apps" / "metalio-brief" / "app.cbor").read_bytes())["rev"], "r9")

    def test_the_manifest_is_deterministic_and_lists_files_with_their_hashes(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            app = make_app(d, "notes", "1.2")
            a, b = apppack.pack(app, "r1"), apppack.pack(app, "r1")
            self.assertEqual(a, b)
            self.assertEqual(next(iter(a)), "app.cbor")
            m = cbor.loads(a["app.cbor"])
            self.assertEqual((m["id"], m["version"], m["rev"], m["system"]), ("notes", "1.2", "r1", False))
            self.assertEqual({f["p"] for f in m["files"]}, {"app.toml", "main.lua", "util.lua"})
            for f in m["files"]:
                self.assertEqual((f["n"], f["h"]), (len(a[f["p"]]), app_manifest.sha256_hex(a[f["p"]])))

    def test_a_package_has_no_system_flag_and_leaves_out_what_the_app_does_not_ship(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            app = make_app(d, "notes", toml_extra="")
            (app / "tests").mkdir()
            (app / "tests" / "t.lua").write_text("x", encoding="utf-8")
            (app / "shots").mkdir()
            (app / "shots" / "a.png").write_bytes(b"x")
            files = apppack.pack(app)
            self.assertEqual(set(files), {"app.cbor", "app.toml", "main.lua", "util.lua"})

    def test_ids_longer_than_the_device_keeps_are_refused(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            app = make_app(d, "a" * 28)
            with self.assertRaises(apppack.PackError):
                apppack.pack(app)

    def test_the_example_app_packs_with_its_icon_and_settings(self):
        files = apppack.pack(ROOT / "examples" / "metalio-brief", "rev")
        m = cbor.loads(files["app.cbor"])
        self.assertEqual(len(m["icon"]), 288)
        self.assertEqual({d["key"] for d in m["decls"]}, {"url", "items", "notify"})
        self.assertEqual(m["widget"], {"sizes": 1, "pass": False})
        self.assertEqual(m["refresh"], {"min": 900, "max": 3600})


if __name__ == "__main__":
    unittest.main()
