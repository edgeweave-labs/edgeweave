"""Whenever the Hub is killed, every file is the old version or the new one, and the next start goes on from there. How quickly a stop ends has nothing to do with it (tests/test_hub_stop.py)."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from hub import opslog
from hub.storage import append_line, remove_folder, sweep
from tests.support import ROOT
from tests.support_killed import KINDS

SLOW = ("remove a device", "restore a device")            # each step starts a Hub: a process of their own
# What writes files in hub/: these two, and two modules that only the command line runs (`weave device`), never a Hub.
WRITERS = {"storage.py", "private.py"} | {"crashdecode.py", "molt_release.py"}
WRITING = re.compile(r"\.write_text\(|\.write_bytes\(|\bsave_png\(|(?<![.\w])open\(.*[\"'][rb]*[wa+][rwab+]*[\"']|open_file\(|os\.(replace|rename|open)\(|shutil\.(rmtree|copy\w*)\(")
# the lock (a file without content that matters), the file of a new trace, the package that `weave app pack` writes
ALLOWED = {"deploystate.py": "os.open(", "trace.py": "open_file(", "apppack.py": "t.write_bytes("}


class KilledTests(unittest.TestCase):
    def test_at_every_step_of_every_kind_of_work(self):
        def run(names):
            return subprocess.run([sys.executable, str(ROOT / "tests" / "support_killed.py"), *names], cwd=ROOT, capture_output=True, text=True, timeout=120)
        with ThreadPoolExecutor(3) as pool:
            done = list(pool.map(run, [[n] for n in SLOW] + [[n for n in KINDS if n not in SLOW]]))
        found = {}
        for p in done:
            self.assertEqual(p.returncode, 0, p.stderr[-1500:])
            found.update(json.loads(p.stdout.splitlines()[-1]))
        self.assertEqual(set(found), set(KINDS))
        for name, r in found.items():
            with self.subTest(name):
                self.assertEqual(r["bad"], [])
                self.assertGreater(r["steps"], 1)
                self.assertGreater(min(r["old"], r["new"]), 0, r)        # kills before and after the moment in which the change counts

    def test_nothing_in_the_hub_writes_files_another_way(self):
        """A new kind of file goes through hub/storage.py, and into KINDS when it is more than one `put`."""
        for p in sorted((ROOT / "hub").glob("*.py")):
            if p.name in WRITERS:
                continue
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                m = WRITING.search(line.split("#")[0])
                if m and ALLOWED.get(p.name, "\0") not in line:
                    self.fail("hub/%s:%d writes by itself: %s" % (p.name, i, line.strip()))


class PiecesTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)

    def test_a_piece_of_a_line_is_read_over_and_goes_with_the_next_line(self):
        p = opslog.path_of(self.dir, "a")
        size = append_line(p, json.dumps({"method": "one"}))
        self.assertEqual(size, p.stat().st_size)
        with open(p, "ab") as f:
            f.write('{"method": "two", "error": "太'.encode()[:-1])                 # cut in the middle of a letter
        self.assertEqual([r["method"] for r in opslog.read(self.dir, "a")], ["one"])
        size = append_line(p, json.dumps({"method": "three"}))
        self.assertEqual([r["method"] for r in opslog.read(self.dir, "a")], ["one", "three"])
        self.assertEqual((size, p.read_bytes().count(b"\n")), (p.stat().st_size, 2))
        p.write_bytes(b"only a piece")
        append_line(p, json.dumps({"method": "four"}))
        self.assertEqual(p.read_text(), '{"method": "four"}\n')

    def test_a_folder_goes_as_a_whole_and_what_a_kill_left_of_it_goes_at_the_next_start(self):
        (self.dir / "a" / "b").mkdir(parents=True)
        (self.dir / ".gone-old" / "b").mkdir(parents=True)
        remove_folder(self.dir / "nothing")
        remove_folder(self.dir / "a")
        self.assertEqual([p.name for p in self.dir.iterdir()], [".gone-old"])
        sweep([self.dir, self.dir / "nothing"])
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_a_folder_whose_parent_cannot_be_written_is_left_quietly(self):
        # 上層改名做不到,就安靜略過(公開版 rmtree 的 ignore_errors 也是這樣),不丟錯。
        # 不用 chmod 0500:GitHub 的容器檢查以 root 跑,權限擋不住 root。用「上層是檔案」觸發同一個
        # OSError 分支(NotADirectoryError,不是 FileNotFoundError),root 和一般使用者下都成立。
        (self.dir / "a-file").write_text("x")
        remove_folder(self.dir / "a-file" / "sub")   # 不丟 OSError
        self.assertTrue((self.dir / "a-file").is_file())


if __name__ == "__main__":
    unittest.main()
