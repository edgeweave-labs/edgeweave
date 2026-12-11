"""hub.apps `installed` and `progress` (hub/appinstall.py `m_installed`, `m_progress`).

`installed` is the read-back that keeps the Hub's record honest: online it asks the device,
stores what the device reported and answers fresh (`stale` False); when the device does not
answer it falls back to the last record as `device_error` with `stale` True; offline it
answers from that same record without calling the device at all. Both guards come first:
an unknown device is `no_such_device` and a known device with no `sys.install` cap is
`not_supported`, online or not, and neither reaches the device or the record.

`progress` only reads the in-memory run record: nothing running is `active` False, a running
install echoes its app/op/step/sent/total (and never the `cancel` flag), whatever step it
is at. It needs only a known device name: the device being offline or having no cap does
not hide a run the Hub itself is driving.
"""
import copy
import unittest

from hub.appinstall import AppInstaller

NODE = "dev1"
OTHER = "dev2"
APP = "demo"
NOW = 1_700_000_000


class FakeCap:
    def __init__(self, cap_id, node_name, kind):
        self.id = cap_id
        self.node_name = node_name
        self.kind = kind


class FakeCaller:
    """Answers `sys.install` `list` calls from canned pages keyed by offset."""

    def __init__(self, pages=None, error=None):
        self.pages = dict(pages or {})
        self.error = error
        self.calls = []

    async def call(self, nid, cap, method, args=None, timeout=None):
        self.calls.append((nid, cap, method, dict(args or {})))
        if self.error is not None:
            return {"ok": False, "error": self.error}
        return self.pages[args["offset"]]


class FakeDeployer:
    """Just enough of the Deployer for AppInstaller._node/_store: known/online/caps, the
    state dict, a fixed clock and a save counter. The real _node and _store run."""

    def __init__(self, known=(), online=None, caps=None, known_caps=(), data=None, caller=None):
        self._names = set(known)
        self._online_map = dict(online or {})
        self._caps = dict(caps or {})
        self._known_caps = list(known_caps)
        self.data = data if data is not None else {}
        self.caller = caller or FakeCaller()
        self.saves = 0

    def _online(self):
        return dict(self._online_map)

    def _known_names(self):
        return set(self._names)

    def _cap_id(self, name, kind):
        return self._caps.get((name, kind))

    def _known(self):
        return list(self._known_caps)

    def save(self):
        self.saves += 1

    def clock(self):
        return NOW


def installer(deployer, running=None):
    s = object.__new__(AppInstaller)
    s.d = deployer
    s._running = dict(running or {})
    s._locks = {}
    s._dicts = {}
    s._meta = {}
    return s


def listing_row(app_id, version="1.0", rev="rev1", store="sd", prev=False):
    return {"id": app_id, "version": version, "rev": rev, "store": store, "prev": prev}


def record_app(version="1.0", rev="rev0", store="sd", prev=False, source="device", at=111):
    return {"version": version, "rev": rev, "store": store, "prev": prev, "source": source, "at": at}


def seed_record(apps=None, builtin=(), sd=True, approved=None, at=111):
    return {"at": at, "sd": sd, "apps": dict(apps or {}), "builtin": list(builtin),
            "approved": dict(approved or {}), "storage": None}


def run(step="download", sent=40, total=100, cancel=False):
    return {"app": APP, "op": "install", "step": step, "sent": sent, "total": total, "cancel": cancel}


def online_deployer(caller, data=None):
    return FakeDeployer(known=(NODE,), online={NODE: "node-42"},
                        caps={(NODE, "sys.install"): "cap-inst-1"}, data=data, caller=caller)


class AppInstallInstalled(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_device_is_no_such_device_and_never_calls_the_device(self):
        caller = FakeCaller()
        s = installer(FakeDeployer(known=(), caller=caller))
        out = await s.m_installed({"node": "ghost"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "no_such_device")
        self.assertIn("ghost", out["message"])
        self.assertEqual(caller.calls, [])
        self.assertEqual(s.d.data, {})

    async def test_known_device_without_sys_install_is_not_supported_offline(self):
        caller = FakeCaller()
        s = installer(FakeDeployer(known=(NODE,), caller=caller))
        out = await s.m_installed({"node": NODE})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "not_supported")
        self.assertIn(NODE, out["message"])
        self.assertEqual(caller.calls, [])

    async def test_online_device_without_sys_install_cap_is_not_supported(self):
        caller = FakeCaller()
        s = installer(FakeDeployer(known=(NODE,), online={NODE: "node-42"}, caller=caller))
        out = await s.m_installed({"node": NODE})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "not_supported")
        self.assertEqual(caller.calls, [])

    async def test_online_success_reads_back_stores_and_reports_fresh(self):
        caller = FakeCaller(pages={0: {"ok": True, "sd": True, "total": 4, "apps": [
            listing_row("demo", rev="r-demo"),
            listing_row("zeta-sys", store="builtin"),
            listing_row("calc", rev="r-calc", prev=True),
            listing_row("alpha-sys", store="builtin"),
        ]}})
        other = seed_record(apps={"keep": record_app(rev="r-keep")})
        data = {"device_apps": {OTHER: copy.deepcopy(other)}}
        s = installer(online_deployer(caller, data=data))
        out = await s.m_installed({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertIsNone(out["code"])
        self.assertEqual(out["reasons"], [])
        self.assertTrue(out["online"])
        self.assertFalse(out["stale"])
        self.assertTrue(out["sd"])
        self.assertEqual(out["message"], "2 apps on %s" % NODE)
        self.assertEqual(set(out), {"ok", "code", "message", "reasons", "online", "stale", "sd", "apps", "builtin"})
        self.assertEqual([a["id"] for a in out["apps"]], ["calc", "demo"])
        self.assertEqual(out["apps"][0]["source"], "device")
        self.assertEqual(out["apps"][0]["at"], NOW)
        self.assertTrue(out["apps"][0]["prev"])
        self.assertEqual(out["builtin"], ["alpha-sys", "zeta-sys"])
        self.assertEqual(caller.calls, [("node-42", "cap-inst-1", "list", {"offset": 0})])
        rec = s.record[NODE]
        self.assertEqual(sorted(rec["apps"]), ["calc", "demo"])
        self.assertEqual(rec["builtin"], ["alpha-sys", "zeta-sys"])
        self.assertTrue(rec["sd"])
        self.assertGreaterEqual(s.d.saves, 1)
        self.assertEqual(s.record[OTHER], other)

    async def test_online_success_pages_through_the_whole_list(self):
        caller = FakeCaller(pages={
            0: {"ok": True, "sd": True, "total": 3, "apps": [listing_row("a1"), listing_row("a2")]},
            2: {"ok": True, "sd": True, "total": 3, "apps": [listing_row("a3")]},
        })
        s = installer(online_deployer(caller))
        out = await s.m_installed({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertEqual([a["id"] for a in out["apps"]], ["a1", "a2", "a3"])
        self.assertEqual([c[3]["offset"] for c in caller.calls], [0, 2])

    async def test_online_success_with_no_apps_reports_zero(self):
        caller = FakeCaller(pages={0: {"ok": True, "sd": False, "total": 0, "apps": []}})
        s = installer(online_deployer(caller))
        out = await s.m_installed({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertEqual(out["message"], "0 apps on %s" % NODE)
        self.assertEqual(out["apps"], [])
        self.assertEqual(out["builtin"], [])
        self.assertFalse(out["sd"])
        self.assertEqual(s.record[NODE]["apps"], {})

    async def test_online_success_keeps_hub_source_at_and_approvals_for_the_same_revision(self):
        caller = FakeCaller(pages={0: {"ok": True, "sd": True, "total": 1, "apps": [
            listing_row("demo", rev="r1")]}})
        data = {"device_apps": {NODE: seed_record(
            apps={"demo": record_app(rev="r1", source="hub", at=111)},
            approved={"demo": ["net"], "gone": ["mic"]})}}
        s = installer(online_deployer(caller, data=data))
        out = await s.m_installed({"node": NODE})
        self.assertTrue(out["ok"])
        got = out["apps"][0]
        self.assertEqual(got["source"], "hub")
        self.assertEqual(got["at"], 111)
        self.assertEqual(s.record[NODE]["approved"], {"demo": ["net"]})

    async def test_online_success_marks_a_changed_revision_as_device_and_restamps_at(self):
        caller = FakeCaller(pages={0: {"ok": True, "sd": True, "total": 1, "apps": [
            listing_row("demo", rev="r2")]}})
        data = {"device_apps": {NODE: seed_record(
            apps={"demo": record_app(rev="r1", source="hub", at=111)})}}
        s = installer(online_deployer(caller, data=data))
        out = await s.m_installed({"node": NODE})
        self.assertTrue(out["ok"])
        got = out["apps"][0]
        self.assertEqual(got["source"], "device")
        self.assertEqual(got["at"], NOW)

    async def test_online_device_error_falls_back_to_the_last_record(self):
        caller = FakeCaller(error="boom")
        seed = seed_record(apps={"demo": record_app(rev="r1")}, builtin=["sys1"])
        data = {"device_apps": {NODE: copy.deepcopy(seed)}}
        s = installer(online_deployer(caller, data=data))
        out = await s.m_installed({"node": NODE})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "device_error")
        self.assertTrue(out["online"])
        self.assertTrue(out["stale"])
        self.assertIn(NODE, out["message"])
        self.assertIn("boom", out["message"])
        self.assertEqual([a["id"] for a in out["apps"]], ["demo"])
        self.assertEqual(out["apps"][0]["rev"], "r1")
        self.assertEqual(s.record[NODE], seed)
        self.assertEqual(s.d.saves, 0)

    async def test_online_device_error_without_a_record_reports_no_apps(self):
        caller = FakeCaller(error="boom")
        s = installer(online_deployer(caller))
        out = await s.m_installed({"node": NODE})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "device_error")
        self.assertTrue(out["stale"])
        self.assertEqual(out["apps"], [])
        self.assertNotIn(NODE, s.record)

    async def test_offline_known_device_reports_the_last_record_without_calling_it(self):
        caller = FakeCaller()
        seed = seed_record(apps={"demo": record_app(rev="r1")}, builtin=["zeta-sys", "alpha-sys"], sd=True)
        data = {"device_apps": {NODE: copy.deepcopy(seed)}}
        known_caps = [FakeCap("cap-inst-1", NODE, "sys.install")]
        s = installer(FakeDeployer(known=(NODE,), known_caps=known_caps, data=data, caller=caller))
        out = await s.m_installed({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertIsNone(out["code"])
        self.assertFalse(out["online"])
        self.assertTrue(out["stale"])
        self.assertTrue(out["sd"])
        self.assertIn("offline", out["message"])
        self.assertEqual([a["id"] for a in out["apps"]], ["demo"])
        self.assertEqual(out["builtin"], ["zeta-sys", "alpha-sys"])
        self.assertEqual(caller.calls, [])
        self.assertEqual(s.record[NODE], seed)
        self.assertEqual(s.d.saves, 0)

    async def test_offline_without_a_record_reports_empty_and_not_sd(self):
        known_caps = [FakeCap("cap-inst-1", NODE, "sys.install")]
        s = installer(FakeDeployer(known=(NODE,), known_caps=known_caps))
        out = await s.m_installed({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertFalse(out["online"])
        self.assertTrue(out["stale"])
        self.assertFalse(out["sd"])
        self.assertEqual(out["apps"], [])
        self.assertEqual(out["builtin"], [])

    async def test_offline_record_without_sd_flag_reports_sd_false(self):
        rec = seed_record(apps={"demo": record_app(rev="r1")})
        del rec["sd"]
        data = {"device_apps": {NODE: rec}}
        known_caps = [FakeCap("cap-inst-1", NODE, "sys.install")]
        s = installer(FakeDeployer(known=(NODE,), known_caps=known_caps, data=data))
        out = await s.m_installed({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertFalse(out["sd"])
        self.assertEqual([a["id"] for a in out["apps"]], ["demo"])


class AppInstallProgress(unittest.IsolatedAsyncioTestCase):
    async def test_progress_unknown_device_is_no_such_device(self):
        out = await installer(FakeDeployer(known=())).m_progress({"node": "ghost"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "no_such_device")
        self.assertIn("ghost", out["message"])

    async def test_progress_unknown_device_never_reports_a_leftover_run(self):
        rec = run()
        s = installer(FakeDeployer(known=()), running={"ghost": rec})
        out = await s.m_progress({"node": "ghost"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "no_such_device")
        self.assertEqual(rec, run())

    async def test_progress_with_nothing_running_is_inactive(self):
        out = await installer(FakeDeployer(known=(NODE,))).m_progress({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertIsNone(out["code"])
        self.assertFalse(out["active"])
        self.assertEqual(out["message"], "no install is running on %s" % NODE)
        self.assertNotIn("app", out)
        self.assertNotIn("step", out)

    async def test_progress_reports_the_running_install_without_leaking_cancel(self):
        rec = run(step="download", sent=40, total=100)
        s = installer(FakeDeployer(known=(NODE,)), running={NODE: rec})
        out = await s.m_progress({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertIsNone(out["code"])
        self.assertTrue(out["active"])
        self.assertIn(APP, out["message"])
        self.assertIn(NODE, out["message"])
        self.assertEqual(set(out), {"ok", "code", "message", "reasons", "active", "app", "op", "step", "sent", "total"})
        self.assertEqual((out["app"], out["op"], out["step"], out["sent"], out["total"]),
                         (APP, "install", "download", 40, 100))
        self.assertNotIn("cancel", out)
        self.assertEqual(rec, run(step="download", sent=40, total=100))

    async def test_progress_echoes_whatever_step_the_run_is_at(self):
        for step in ("prepare", "download", "check", "swap"):
            with self.subTest(step=step):
                rec = run(step=step)
                s = installer(FakeDeployer(known=(NODE,)), running={NODE: rec})
                out = await s.m_progress({"node": NODE})
                self.assertTrue(out["active"])
                self.assertEqual(out["step"], step)

    async def test_progress_only_reports_that_devices_run(self):
        s = installer(FakeDeployer(known=(NODE, OTHER)), running={OTHER: run()})
        out = await s.m_progress({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertFalse(out["active"])
        out = await s.m_progress({"node": OTHER})
        self.assertTrue(out["active"])

    async def test_progress_does_not_need_the_device_online_or_capable(self):
        # Known name only: no online entry, no sys.install cap anywhere.
        s = installer(FakeDeployer(known=(NODE,)), running={NODE: run()})
        out = await s.m_progress({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertTrue(out["active"])
        self.assertEqual(out["app"], APP)


if __name__ == "__main__":
    unittest.main()
