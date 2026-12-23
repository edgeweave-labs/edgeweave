"""What the Hub writes about devices and apps is for the person who runs it: every file 0600 and every folder 0700, whatever the umask and whatever the folder above allows."""
import asyncio
import json
import os
import stat
import tempfile
import types
import unittest
from pathlib import Path

from hub import debuglog, nodehealth, private, triallog
from hub.firmware import FirmwareManager
from hub.opslog import OpsLog
from hub.storage import Storage
from hub.trace import Trace


class PrivateFiles(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="ew-private-", dir="/var/tmp")
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name) / "state"
        self.dir.mkdir(mode=0o755)
        self.addCleanup(os.umask, os.umask(0o022))

    def test_a_device_file_is_written_to_and_not_changed(self):
        """`weave hub --trace /dev/null`: the mode and the length of a device are not the Hub's."""
        before = os.stat("/dev/null").st_mode
        t = Trace("/dev/null")
        t.emit("x")
        t.close()
        self.assertEqual(os.stat("/dev/null").st_mode, before)

    def test_every_writer(self):
        entry = {"key": "k1", "node": "n1", "at": 1.0}
        t = Trace(str(self.dir / "trace.jsonl"))
        t.emit("x")
        t.close()
        debuglog._store(self.dir, "n1", entry, "text", 5)
        triallog._store(self.dir, "n2", entry, "text", 5)
        health = object.__new__(nodehealth.NodeHealth)
        hub = types.SimpleNamespace(storage=Storage())
        health.hub, health.dir, health.max_entries = hub, self.dir, 5

        async def records():
            await health._append("n3", entry)
            await health._update("n3", "k1", more=1)
        asyncio.run(records())
        ops = object.__new__(OpsLog)
        ops.dir, ops.max_bytes = self.dir, 200
        for _ in range(9):
            ops._append("n4", entry)
        fw = object.__new__(FirmwareManager)
        fw.hub, fw.dir = hub, private.folder(self.dir / "firmware")
        fw._write_status("n5", entry)
        hub.storage.append(self.dir / "more.log", "x")
        files = [p for p in self.dir.rglob("*") if p.is_file()]
        self.assertGreaterEqual(len(files), 7)
        self.assertEqual({str(p.relative_to(self.dir)): oct(stat.S_IMODE(p.stat().st_mode)) for p in files}, {str(p.relative_to(self.dir)): "0o600" for p in files})
        folders = [p for p in self.dir.rglob("*") if p.is_dir()]
        self.assertEqual({str(p.relative_to(self.dir)): oct(stat.S_IMODE(p.stat().st_mode)) for p in folders}, {str(p.relative_to(self.dir)): "0o700" for p in folders})
        self.assertEqual(json.loads(nodehealth.resets_path(self.dir, "n3").read_text(encoding="utf-8")), {**entry, "more": 1})
        self.assertEqual(debuglog.log_path(self.dir, "n1", "k1").read_text(encoding="utf-8"), "text")

    def test_a_trace_that_was_readable_for_everybody_is_not_any_more(self):
        p = self.dir / "trace.jsonl"
        p.write_text("old", encoding="utf-8")
        t = Trace(str(p))
        t.close()
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
