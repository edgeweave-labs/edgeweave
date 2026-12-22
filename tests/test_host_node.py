"""The service node (hostnode/, `weave service`): a program on this computer that offers capabilities. It is not a device and not a simulated one."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hostnode.node import HostNode
from tests.support_async import TOKEN, asynctest
from tests.support_deploy import TOKEN as LIVE_TOKEN, ProdEnv

ROOT = Path(__file__).resolve().parent.parent


class HostNodeTests(unittest.TestCase):
    @asynctest
    async def test_it_offers_what_the_board_file_declares_and_nothing_to_press(self, env):
        node = HostNode("host-services", "host", TOKEN, sandbox=True)
        self.addAsyncClose(env, node)
        await node.connect("127.0.0.1", env.hub.port)
        viewer = await env.client("viewer")
        got = await viewer.rpc(node.client.node_id, "clock", "now", {})
        self.assertIn("epoch", json.dumps(got))
        self.assertNotIn("sim.control", {c["kind"] for c in node.caps})

    def addAsyncClose(self, env, node):
        class Closer:
            close = node.close
        env.clients.append(Closer)

    def test_a_board_with_a_screen_has_no_provider_here(self):
        code = "from hostnode.node import HostNode\nHostNode('waveshare-esp32-c6-touch-lcd-1.83')"
        r = subprocess.run([sys.executable, "-c", "import sdk_path; " + code.replace("\n", "; ")], cwd=ROOT, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no provider for", r.stderr)

    def test_the_hub_calls_it_a_host_service(self):
        async def go():
            async with ProdEnv() as env:
                node = HostNode("host-services", "host", LIVE_TOKEN, sandbox=True)
                await node.connect("127.0.0.1", env.hub.port)
                try:
                    kind = env.deployer._kind_of("host")
                    refused = await env.call("register_node", node="host", kind="device")
                    return kind, refused["ok"]
                finally:
                    await node.close()
        kind, may_be_registered = asyncio.run(go())
        self.assertEqual(kind, "service")
        self.assertFalse(may_be_registered)


class NodeCommandTests(unittest.TestCase):
    def weave(self, *args, hub_file):
        return [sys.executable, "bin/weave", "--hub-file", str(hub_file), *args]

    def test_weave_node_joins_a_hub_and_refuses_a_device_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            hub_file = Path(tmp) / "hub.json"
            env = {**os.environ, "EDGEWEAVE_LANG": "en"}
            hub = subprocess.Popen(self.weave("hub", "--trace", str(Path(tmp) / "t.jsonl"), hub_file=hub_file), cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
            try:
                hub.stdout.readline()
                node = subprocess.Popen(self.weave("service", "host-services", "--name", "host", "--sandbox", hub_file=hub_file), cwd=ROOT, env=env,
                                        stdout=subprocess.PIPE, text=True)
                try:
                    self.assertIn("host is connected to the Hub", node.stdout.readline())
                finally:
                    node.terminate()
                    node.communicate()
                r = subprocess.run(self.weave("service", "waveshare-esp32-c6-touch-lcd-1.83", hub_file=hub_file), cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)
                self.assertEqual(r.returncode, 2)
                self.assertIn("is a device", r.stdout + r.stderr)
            finally:
                hub.terminate()
                hub.communicate()


if __name__ == "__main__":
    unittest.main()
