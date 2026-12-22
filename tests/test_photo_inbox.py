"""hostnode/photoinbox.py: the host side of photo.inbox. A picture that a device sent as a blob (hub/blob.py: begin, chunk, commit, then the call that carries the handle) is filed in one fixed folder
on the host: EDGEWEAVE_PHOTO_INBOX_DIR, default ~/Pictures/edgeweave-inbox/. The app never names a path; the host decides the file name and never overwrites a file."""
import hashlib
import os
import shutil
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from hub import blob as B

JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 40 + b"\xff\xd9"          # 10,246 bytes: more than three chunks


def inbox_mod():
    try:
        from hostnode import photoinbox
    except ImportError as e:
        raise AssertionError("hostnode/photoinbox.py is missing: %s" % e) from None
    return photoinbox


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = self.tmp / "inbox"                                    # not created yet: the inbox makes it
        self.m = inbox_mod()
        self.t = [1_800_000_000.0]
        self.box = self.m.PhotoInbox(self.folder, clock=lambda: self.t[0])

    def files(self):
        return sorted(p for p in self.folder.iterdir()) if self.folder.exists() else []


class Folder(Case):
    def test_the_folder_comes_from_the_environment_with_a_fixed_default(self):
        with mock.patch.dict(os.environ, {"EDGEWEAVE_PHOTO_INBOX_DIR": str(self.tmp / "x")}):
            self.assertEqual(self.m.inbox_dir(), self.tmp / "x")
        env = {k: v for k, v in os.environ.items() if k != "EDGEWEAVE_PHOTO_INBOX_DIR"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(self.m.inbox_dir(), Path("~/Pictures/edgeweave-inbox").expanduser())


class Save(Case):
    def test_a_jpeg_is_written_whole_and_the_answer_says_where(self):
        r = self.box.save(JPEG, "image/jpeg")
        self.assertIs(r["ok"], True, r)
        (f,) = self.files()
        self.assertEqual(f.name, r["name"])
        self.assertTrue(f.name.endswith(".jpg"))
        self.assertEqual(f.read_bytes(), JPEG)
        self.assertEqual(r["bytes"], len(JPEG))
        self.assertEqual(r["sha256"], hashlib.sha256(JPEG).hexdigest())

    def test_nothing_is_overwritten_and_no_temporary_file_stays(self):
        a = self.box.save(JPEG, "image/jpeg")
        b = self.box.save(JPEG, "image/jpeg")                               # the same picture in the same second
        other = JPEG[:-3] + b"\x01\xff\xd9"
        c = self.box.save(other, "image/jpeg")
        names = [a["name"], b["name"], c["name"]]
        self.assertEqual(len(set(names)), 3, names)
        self.assertEqual([p.name for p in self.files()], sorted(names), "only the three pictures, no temporary file")

    def test_refusals_say_why_and_write_nothing(self):
        cases = [
            (JPEG, "image/png", "bad_type"),
            (b"", "image/jpeg", "bad_jpeg"),
            (b"GIF89a" + JPEG, "image/jpeg", "bad_jpeg"),
            (JPEG[:-2], "image/jpeg", "bad_jpeg"),                          # cut short on the way
            (b"\xff\xd8\xff" + b"\x00" * (B.MAX_BLOB) + b"\xff\xd9", "image/jpeg", "too_big"),
        ]
        for data, typ, why in cases:
            with self.subTest(why=why, n=len(data)):
                r = self.box.save(data, typ)
                self.assertIs(r["ok"], False)
                self.assertTrue(r["error"].startswith(why), r)
        self.assertEqual(self.files(), [])

    def test_a_folder_that_cannot_be_written_is_an_answer_not_a_crash(self):
        self.folder.write_bytes(b"a file where the folder should be")
        r = self.box.save(JPEG, "image/jpeg")
        self.assertIs(r["ok"], False)
        self.assertTrue(r["error"].startswith("unavailable"), r)


class FromADevice(Case):
    """The whole way: the device's system layer sends the picture to the Hub in chunks (hub.blob), the call that carries the handle reaches the inbox with the bytes."""

    def test_a_picture_sent_in_chunks_is_filed_byte_for_byte(self):
        import contract
        hub = types.SimpleNamespace(clock=lambda: 0.0, node_down_hooks=[], trace=types.SimpleNamespace(emit=lambda *a, **k: None))
        blobs = B.Blobs(hub, types.SimpleNamespace(c=contract.load(), ck=None))
        ep = types.SimpleNamespace(node_id=42)
        self.assertEqual(blobs.m_begin(ep, {"id": 7, "size": len(JPEG), "type": "image/jpeg"})[0], None)
        for off in range(0, len(JPEG), B.CHUNK_MAX):
            self.assertEqual(blobs.m_chunk(ep, {"id": 7, "offset": off, "data": JPEG[off:off + B.CHUNK_MAX]})[0], None)
        self.assertEqual(blobs.m_commit(ep, {"id": 7, "sha256": hashlib.sha256(JPEG).hexdigest()})[0], None)
        args = blobs.take(42, {"data": {"$blob": 7, "size": len(JPEG), "type": "image/jpeg"}, "type": "image/jpeg"})
        r = self.box.save(**args)
        self.assertIs(r["ok"], True, r)
        self.assertEqual((self.folder / r["name"]).read_bytes(), JPEG)


if __name__ == "__main__":
    unittest.main()
