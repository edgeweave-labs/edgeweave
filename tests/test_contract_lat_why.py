"""PowerRecord.lat_why and the contract evolution rule, seen from the Hub (SDK contract_version 0 -> 1).

A device that adds an optional field it sends bumps contract_version, so that a Hub that does not know the field yet tolerates it (docs/capability-contract.md, "Evolution rule").
Two Hubs are in question: one of the same version as the device (knows lat_why) and an older one (does not). Everything else stays strict."""
import copy
import unittest

import contract
from contract.types import Checker

WHY = [{"kind": "tap", "why": "partial", "count": 5}, {"kind": "tap", "why": "debt", "count": 1}]


def woke(**power_extra):
    power = {"mv": 4000, "awake_ms": [1, 2, 3, 4], "asleep_ms": 5, "ticks": 6, "syncs": 7}
    power.update(power_extra)
    return {"reason": "first_boot", "missed": 0, "failures": 0, "offline": False, "power": power}


def woke_type():
    return contract.base()["capabilities"]["node.sleep"]["data"]["woke"]["type"]


class TheHubThatKnowsTheField(unittest.TestCase):
    def test_the_contract_is_version_1_and_lat_why_is_a_known_optional_field(self):
        c = contract.base()
        self.assertGreaterEqual(c["version"], 1)
        self.assertEqual(c["types"]["PowerRecord"]["lat_why"], "list<LatWhyEntry>?")
        self.assertEqual(c["enums"]["LatWhy"], ["partial", "debt", "piggyback", "page"])

    def test_a_node_of_the_same_version_sends_lat_why_and_it_is_accepted_and_kept(self):
        v = contract.version()
        got = contract.checker().for_peer("pda-1", v).check(woke_type(), woke(lat_why=WHY))
        self.assertEqual(got["power"]["lat_why"], WHY)

    def test_a_device_that_does_not_send_it_still_passes(self):
        self.assertNotIn("lat_why", contract.checker().for_peer("pda-1", contract.version()).check(woke_type(), woke())["power"])

    def test_the_manifest_of_such_a_node_declares_the_version(self):
        raw = {"name": "pda-1", "board": "b", "caps": [], "contract_version": contract.version()}
        self.assertEqual(contract.declared_version(raw), contract.version())

    def test_a_wrong_class_or_count_is_refused_whatever_the_version(self):
        ck = contract.checker().for_peer("pda-1", contract.version() + 1)
        for bad in ([{"kind": "tap", "why": "mystery", "count": 1}], [{"kind": "tap", "why": "partial", "count": "many"}], [{"kind": "tap", "why": "partial"}]):
            with self.assertRaises(Exception, msg=bad):
                ck.check(woke_type(), woke(lat_why=bad))


class TheRuleStaysStrictForTheSameVersion(unittest.TestCase):
    def test_an_unknown_field_from_a_node_of_the_same_version_is_refused_as_before(self):
        entry = dict(WHY[0], extra=1)
        with self.assertRaises(Exception):
            contract.checker().for_peer("pda-1", contract.version()).check(woke_type(), woke(lat_why=[entry]))
        with self.assertRaises(Exception):
            contract.checker().for_peer("pda-1", contract.version()).check(woke_type(), woke(mystery=1))

    def test_an_unknown_field_from_a_node_that_declared_nothing_is_refused(self):
        with self.assertRaises(Exception):
            contract.checker().for_peer("pda-1", None).check(woke_type(), woke(mystery=1))

    def test_the_fully_strict_checker_refuses_it_too(self):
        with self.assertRaises(Exception):
            contract.checker().check(woke_type(), woke(mystery=1))


class AnOlderHub(unittest.TestCase):
    """A Hub whose contract does not know lat_why yet: simulated by taking the field out of the contract it checks with. The device declares version 1, the Hub is version 0."""

    def old_hub_contract(self):
        c = copy.deepcopy(contract.base())
        c["version"] = 0
        del c["types"]["PowerRecord"]["lat_why"]
        return c

    def test_the_device_that_declared_a_newer_version_is_tolerated_and_the_field_is_dropped(self):
        old = self.old_hub_contract()
        got = Checker(old).for_peer("pda-1", 1).check(woke_type(), woke(lat_why=WHY))
        self.assertNotIn("lat_why", got["power"])
        self.assertEqual(got["power"]["mv"], 4000)

    def test_the_same_record_from_a_device_that_declared_version_0_is_refused_by_that_hub(self):
        with self.assertRaises(Exception):
            Checker(self.old_hub_contract()).for_peer("pda-1", 0).check(woke_type(), woke(lat_why=WHY))


if __name__ == "__main__":
    unittest.main()
