"""For a program that a test starts with this folder in its PYTHONPATH (Python imports `sitecustomize` by itself): whatever has to wait for the disk (a sync, a rename, a file that goes away) takes
as many seconds as the file $EDGEWEAVE_TEST_DISK says at that moment. No file: no wait."""
import os
import time


def _wait():
    try:
        with open(os.environ["EDGEWEAVE_TEST_DISK"], encoding="ascii") as f:
            seconds = float(f.read() or 0)
    except (KeyError, OSError):
        return
    time.sleep(seconds)


def _slow(fn):
    def f(*args, **kw):
        _wait()
        return fn(*args, **kw)
    return f


os.fsync = lambda fd: _wait()
os.replace, os.unlink = _slow(os.replace), _slow(os.unlink)
