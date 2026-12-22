"""The directory (every device with all it declares) goes to its subscribers in one message. The Hub keeps it inside that message: the declaration that does not fit is refused, by itself,
and the workbench does not depend on when the directory comes."""
import asyncio
import unittest

from contract import cbor
from hub.hub import MAX_PAYLOAD
from link import message as M
from tests.paths import TEST_BOARDS
from tests.support_async import TOKEN, asynctest, screen_decl, temp_decl
from workbench.core import Workbench


def many(n):
    """A declaration with n sensors: about 60 bytes each."""
    return [temp_decl("sensor-%05d" % i, 0x100 + i) for i in range(n)]


class HubTests(unittest.TestCase):
    async def _seen(self, env):
        tool = await env.client("look-%d" % len(env.clients))
        d = await tool.watch_directory()
        return sorted(n["name"] for n in d["nodes"])

    @asynctest
    async def test_a_declaration_out_of_all_proportion_is_refused_and_says_why(self, env):
        await env.client("small", [screen_decl()])
        with self.assertRaises(ConnectionError):
            await env.client("huge", many(5000))
        self.assertEqual(await self._seen(env), ["small"])
        self.assertIn("too_large: ", env.hub.refusals.get("huge")["reason"])
        self.assertEqual(env.trace.find("node_down"), [])

    @asynctest
    async def test_the_device_that_does_not_fit_any_more_is_the_one_that_waits(self, env):
        self.assertEqual(env.hub.directory.max_bytes, MAX_PAYLOAD)
        env.hub.directory.max_bytes = 100_000                           # the same rule with devices of a usual size: a full directory of 1 MiB takes a while to fill
        names = []
        with self.assertRaises(ConnectionError):
            for i in range(100):
                await env.client("d%02d" % i, many(100))
                names.append("d%02d" % i)
        self.assertGreater(len(names), 5)
        self.assertEqual(await self._seen(env), names)
        self.assertLessEqual(len(cbor.dumps(env.hub.directory.snapshot())), 100_000)
        late = "d%02d" % len(names)
        self.assertIn("too_large: ", env.hub.refusals.get(late)["reason"])
        await env.client("little", [temp_decl()])                      # there is room for a small one
        await env.clients[0].close()                                    # one goes: now the one that waited fits
        while env.hub.directory.find_node(names[0]):
            await asyncio.sleep(0.01)
        await env.client(late, many(100))
        self.assertEqual(await self._seen(env), sorted(names[1:] + [late, "little"]))
        self.assertIsNone(env.hub.refusals.get(late))

    @asynctest
    async def test_a_connected_device_that_declares_too_much_keeps_what_it_had(self, env):
        node = await env.client("one", [temp_decl()])
        manifest = {"auth": TOKEN, "name": "one", "node_id": node.node_id, "boot_id": node.boot_id, "board": "test-board", "caps": many(5000)}
        self.assertEqual(await node.publish(node.T["manifest"], cbor.dumps(manifest)), M.ACK_REJECTED)
        self.assertEqual(len(env.hub.directory.snapshot()["nodes"][0]["caps"]), 1)
        self.assertEqual(await self._seen(env), ["one"])


class WorkbenchTests(unittest.TestCase):
    @asynctest
    async def test_the_workbench_starts_without_the_directory_and_shows_the_devices_when_it_comes(self, env):
        env.hub.broker.retained.clear()                                 # nothing to hand out until something changes
        wb = Workbench({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}, TEST_BOARDS)
        wb.DIRECTORY_WAIT = 0.05
        await wb.start()
        try:
            self.assertTrue(wb.connected)
            self.assertEqual(wb.nodes_view(), [])
            await env.client("late", [temp_decl()])
            while not wb.nodes:
                await asyncio.sleep(0.01)
            self.assertEqual([(n["name"], n["online"]) for n in wb.nodes_view()], [("late", True)])
        finally:
            await wb.stop()


if __name__ == "__main__":
    unittest.main()
