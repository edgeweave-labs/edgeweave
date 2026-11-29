"""A contract 4 device whose manifest carries its Bluetooth address (the optional `ble`, SDK 8af0eec) is accepted by the Hub and registered.

Why this exists: `ble` was added to Manifest inside contract_version 4. A Hub pinned to an SDK of contract 4 *without* `ble` (156b400) checks a
contract 4 node strictly (same version, no tolerance) and rejects the whole manifest: the device cannot check in and its trial image goes back.
A Hub of contract 3 tolerates the node but drops the unknown field, so the address never reaches hub.devices. Only an SDK whose Manifest defines `ble`
(8af0eec or newer) gives the right answer, and these tests go through the Hub's real manifest path (CBOR payload -> _check_manifest_payload -> node_up).
"""
import unittest

import contract
from contract import cbor
from link import message as M
from tests.support_deploy import EPAPER
from tests.test_hub_devices import DevEnv, run

A1 = "AA:BB:CC:DD:EE:01"


def manifest_of(env, name, **extra):
    rec = next(r for r in env.hub.registry.values() if r.name == name and r.ep is not None)
    m = {"auth": "", "name": name, "node_id": rec.node_id, "boot_id": rec.boot_id, "board": rec.board,
         "caps": [{"id": c["id"], "kind": c["kind"], "spec": c["spec"], "data": c["data"], "methods": c["methods"]} for c in rec.caps]}
    m.update(extra)
    return rec, m


class ThePinnedContract(unittest.TestCase):
    def test_the_sdk_contract_is_4_or_newer_and_its_manifest_defines_ble(self):
        c = contract.base()
        self.assertGreaterEqual(c["version"], 4, "the SDK submodule must be pinned to 8af0eec or newer")
        self.assertEqual(c["types"]["Manifest"].get("ble"), "text?", "the pinned SDK's Manifest has no optional ble: pin 8af0eec or newer")


class AContract4NodeWithBle(unittest.TestCase):
    def test_its_manifest_passes_the_hubs_check_and_keeps_ble(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                _, m = manifest_of(env, "e1", contract_version=4, ble=A1)
                got, declared = env.hub._check_manifest_payload(cbor.dumps(m))
                self.assertEqual(declared, 4)
                self.assertEqual(got.get("ble"), A1)
        run(go())

    def test_the_hub_accepts_the_check_in_and_registers_the_address(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                self.assertIsNone((await env.device("e1"))["ble"])
                rec, m = manifest_of(env, "e1", contract_version=4, ble="aa:bb:cc:dd:ee:01")
                self.assertEqual(env.hub._republish_manifest(rec.ep, cbor.dumps(m)), M.ACK_ACCEPTED)
                self.assertNotIn("manifest_rejected", [e["ev"] for e in env.hub.trace.events])
                d = await env.device("e1")
                self.assertEqual(d["ble"], A1)
                self.assertEqual(d.get("ble_source"), "device")
        run(go())

    def test_a_node_of_the_hubs_own_version_is_still_checked_strictly(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                _, m = manifest_of(env, "e1", contract_version=contract.version(), ble=A1, mystery=1)
                with self.assertRaises(ValueError):
                    env.hub._check_manifest_payload(cbor.dumps(m))
        run(go())


if __name__ == "__main__":
    unittest.main()
