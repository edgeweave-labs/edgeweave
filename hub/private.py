"""Files and folders that are only for the person who runs this program (0600 and 0700), whatever the umask is and whatever the folder above allows. Everything the Hub writes about devices and
apps goes through here: records, logs, traces, status files."""
import os
import stat
from pathlib import Path


def folder(path):
    """Make the folder and those above it that are missing. One that is there keeps its mode: it may be somebody's choice."""
    path = Path(path)
    for p in [*reversed(path.parents), path]:
        if not p.is_dir():
            p.mkdir(mode=0o700, exist_ok=True)
    return path


def open_file(path, mode="w"):
    """open() for writing text ("w", "a") or bytes ("wb"). A file that is there already and is open to others is closed to them first."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | (os.O_APPEND if "a" in mode else 0), 0o600)
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):              # the mode and the length of a device (/dev/null) are not ours
            os.fchmod(fd, 0o600)
            if "a" not in mode:
                os.ftruncate(fd, 0)
        return os.fdopen(fd, mode, encoding=None if "b" in mode else "utf-8")
    except BaseException:
        os.close(fd)
        raise


def replace(path, data):
    """Put `data` (text or bytes) in the place of the file in one step: whoever reads sees the old file or the new one."""
    path = Path(path)
    folder(path.parent)
    tmp = path.with_suffix(".tmp")
    with open_file(tmp, "wb") as f:
        f.write(data.encode("utf-8") if isinstance(data, str) else data)
    os.replace(tmp, path)
