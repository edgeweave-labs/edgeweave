"""weave device health: a device that reported a Bluetooth address the Hub could not record (so the host's BLE bridge does not look for it) says so,
read from the Hub's own state in the state directory, next to the check-ins in the trace."""
import os
import shutil
import unittest
from unittest import mock

from cli import health
from tests.support_deploy import C6, EPAPER
from tests.test_ble_self_register import A1, check_in
from tests.test_hub_devices import DevEnv, run
from tests.test_timeline import Fixture, at, checkin

HINT = "沒登記藍牙位址，主機不會去找它"


class HealthBleHintTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "zh-TW"})  # the hint follows the language setting; pin it so the text does not depend on the caller's LANG
        p.start()
        self.addCleanup(p.stop)
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)

    def _state_with_a_refused_address(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.add_node("c1", C6)
                check_in(env, "e1", ble=A1)
                check_in(env, "c1", ble=A1)
                env.deployer.save()
                shutil.copy(env.state_path / "state.json", self.fx.dir / "state.json")
        run(go())

    def _health(self, node):
        self.fx.trace("09:59:00", checkin(at("10:00:00"), node=node) + checkin(at("10:05:00"), node=node))
        r = health.build(self.fx.dir, node, at("09:00:00"), now=at("10:30:00"))
        return r, "\n".join(health.render(r))

    def test_the_device_whose_address_was_refused_gets_the_hint(self):
        self._state_with_a_refused_address()
        r, text = self._health("c1")
        self.assertIn(HINT, text)
        self.assertIn("e1", text)
        self.assertIn("ble", health.as_json(r))

    def test_the_device_that_holds_the_address_has_no_hint(self):
        self._state_with_a_refused_address()
        _, text = self._health("e1")
        self.assertNotIn(HINT, text)

    def test_no_state_file_means_no_hint_and_no_error(self):
        _, text = self._health("e1")
        self.assertNotIn(HINT, text)


if __name__ == "__main__":
    unittest.main()
