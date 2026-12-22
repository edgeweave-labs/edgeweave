"""The trace (files kept for days, and the events the workbench shows) never holds a password: a text under a secret-looking name is written as [hidden]."""
import json
import tempfile
import unittest
from pathlib import Path

from hub.trace import HIDDEN, Trace

SECRET = "test-horse-battery-staple"


class TraceSecrets(unittest.TestCase):
    def test_a_password_in_the_arguments_of_a_call_is_hidden(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            p = Path(d) / "trace.jsonl"
            t = Trace(p)
            t.emit("rpc_request", method="join", args={"ssid": "home", "password": SECRET, "hidden": True})
            t.emit("deploy_settings", settings={"api_token": SECRET, "deep": [{"wifi_password": SECRET}], "token": None, "max_tokens": 5})
            t.close()
            self.assertNotIn(SECRET, p.read_text(encoding="utf-8"))
            self.assertNotIn(SECRET, json.dumps(t.events))
            self.assertEqual(t.events[0]["args"], {"ssid": "home", "password": HIDDEN, "hidden": True})      # that there was one stays visible
            self.assertEqual(t.events[1]["settings"], {"api_token": HIDDEN, "deep": [{"wifi_password": HIDDEN}], "token": None, "max_tokens": 5})


if __name__ == "__main__":
    unittest.main()
