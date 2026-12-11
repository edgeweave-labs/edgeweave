"""hub.apps `cancel` (hub/appinstall.py `m_cancel`): which installs can still be stopped.

An install that is only being prepared or downloaded can be cancelled: the Hub sets the
run's `cancel` flag and the push aborts, nothing changes on the device. Once the files are
in and the device is checking/swapping them in (the commit is the point of no return) a
cancel is refused as `too_late` and must not set the flag. With nothing running the answer
is `not_active`, and an unknown device is refused as `no_such_device` before either of
those — the guard comes first, so a stale run record can never be cancelled by name.
"""
import unittest

from hub.appinstall import AppInstaller

NODE = "dev1"
APP = "demo"


class FakeDeployer:
    """Just enough of the Deployer for AppInstaller._node: which names are known devices."""

    def __init__(self, known):
        self._names = set(known)

    def _online(self):
        return {}

    def _known_names(self):
        return set(self._names)

    def _cap_id(self, name, kind):
        return None

    def _known(self):
        return []


def store(known=(NODE,), running=None):
    s = object.__new__(AppInstaller)
    s.d = FakeDeployer(known)
    s._running = dict(running or {})
    return s


def run(step="download", cancel=False):
    return {"app": APP, "op": "install", "step": step, "sent": 0, "total": 0, "cancel": cancel}


class AppInstallCancel(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_in_prepare_sets_the_flag(self):
        rec = run(step="prepare")
        out = await store(running={NODE: rec}).m_cancel({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertIsNone(out["code"])
        self.assertIn(APP, out["message"])
        self.assertTrue(rec["cancel"])

    async def test_cancel_in_download_sets_the_flag(self):
        # download is the last step that can still be cancelled (the guard boundary).
        rec = run(step="download")
        out = await store(running={NODE: rec}).m_cancel({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertIsNone(out["code"])
        self.assertTrue(rec["cancel"])

    async def test_cancelling_twice_while_still_downloading_stays_ok(self):
        rec = run(step="download", cancel=True)
        out = await store(running={NODE: rec}).m_cancel({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertTrue(rec["cancel"])

    async def test_nothing_running_is_not_active(self):
        s = store()
        out = await s.m_cancel({"node": NODE})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "not_active")
        self.assertEqual(s._running, {})

    async def test_cancel_at_check_is_too_late_and_leaves_the_flag_clear(self):
        rec = run(step="check")
        out = await store(running={NODE: rec}).m_cancel({"node": NODE})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "too_late")
        self.assertIn(APP, out["message"])
        self.assertFalse(rec["cancel"])

    async def test_cancel_at_swap_is_too_late_and_leaves_the_flag_clear(self):
        rec = run(step="swap")
        out = await store(running={NODE: rec}).m_cancel({"node": NODE})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "too_late")
        self.assertFalse(rec["cancel"])

    async def test_cancel_at_any_other_step_is_too_late(self):
        rec = run(step="committed")
        out = await store(running={NODE: rec}).m_cancel({"node": NODE})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "too_late")
        self.assertFalse(rec["cancel"])

    async def test_unknown_device_is_no_such_device_not_not_active(self):
        out = await store(known=()).m_cancel({"node": "ghost"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "no_such_device")

    async def test_unknown_device_never_sets_the_flag(self):
        # The guard comes first: even a leftover run record for an unknown name is refused.
        rec = run(step="download")
        out = await store(known=(), running={"ghost": rec}).m_cancel({"node": "ghost"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "no_such_device")
        self.assertFalse(rec["cancel"])

    async def test_cancelling_one_device_leaves_another_alone(self):
        mine, other = run(), run()
        s = store(known=(NODE, "dev2"), running={NODE: mine, "dev2": other})
        out = await s.m_cancel({"node": NODE})
        self.assertTrue(out["ok"])
        self.assertTrue(mine["cancel"])
        self.assertFalse(other["cancel"])


if __name__ == "__main__":
    unittest.main()
