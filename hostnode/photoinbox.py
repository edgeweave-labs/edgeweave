"""hostnode/photoinbox.py: the host side of photo.inbox. A whole JPEG that a device sent as a blob (hub/blob.py) is filed in one
fixed folder on the host: EDGEWEAVE_PHOTO_INBOX_DIR, default ~/Pictures/edgeweave-inbox/. The app never names a path; the host
picks the file name and never overwrites a file."""
import hashlib
import os
import time
from pathlib import Path

from hub.blob import MAX_BLOB
from hub.storage import Storage, sync_dir
from plugins import offers

ENV = "EDGEWEAVE_PHOTO_INBOX_DIR"
DEFAULT = "~/Pictures/edgeweave-inbox"
TYPE = "image/jpeg"


def inbox_dir():
    return offers.own_path(ENV, DEFAULT, "photo-inbox")


def _fail(error):
    return {"ok": False, "error": error}


class PhotoInbox:
    def __init__(self, folder=None, clock=time.time, storage=None):
        self.folder = Path(folder) if folder is not None else inbox_dir()
        self.clock = clock
        self.storage = storage or Storage()

    async def receive(self, data, type):
        """`save` for a node that serves requests: only this answer waits for the disk."""
        return await self.storage.run(self.save, data, type)

    def save(self, data, type):
        """File a picture and answer when it is on the disk. It waits for the disk: on an event loop use `receive`."""
        if type != TYPE:
            return _fail("bad_type: only %s is accepted (got %r)" % (TYPE, type))
        data = bytes(data)
        if len(data) > MAX_BLOB:
            return _fail("too_big: a picture is at most %d bytes (this one is %d)" % (MAX_BLOB, len(data)))
        if len(data) < 6 or data[:3] != b"\xff\xd8\xff" or data[-2:] != b"\xff\xd9":
            return _fail("bad_jpeg: not a whole JPEG (must start with FFD8FF and end with FFD9)")
        digest = hashlib.sha256(data).hexdigest()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
        tmp = None
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.folder / (".incoming-%d-%s.tmp" % (os.getpid(), os.urandom(4).hex()))
            with open(tmp, "xb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            for n in range(1000):
                name = "%s-%s%s.jpg" % (stamp, digest[:8], "" if n == 0 else "-%d" % n)
                try:
                    os.link(tmp, self.folder / name)      # fails if the name exists: never overwrites
                except FileExistsError:
                    continue
                sync_dir(self.folder)
                return {"ok": True, "name": name, "bytes": len(data), "sha256": digest}
            return _fail("unavailable: no free file name in %s" % self.folder)
        except OSError as e:
            return _fail("unavailable: %s" % e)
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
