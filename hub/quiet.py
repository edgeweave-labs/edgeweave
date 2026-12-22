"""Waiting until an app has done what it had to do: for whoever starts an app and then looks at what it drew."""
import asyncio
import time


def photo_pending(hub):
    """How many photo.library.next calls were passed to a device and somebody still waits for the answer. Converting a picture takes a few hundred
    milliseconds in a thread and the Hub sees no event meanwhile, so "quiet for a moment" alone would wrongly mean all callbacks are done."""
    n = 0
    for e in hub.trace.events:
        if e.get("cap") == "photos" and e.get("method") == "next":
            if e["ev"] == "rpc_request" and e.get("status") == "forwarded":
                n += 1
            elif e["ev"] in ("rpc_reply", "rpc_dropped"):                # answered, or the one who asked is gone
                n -= 1
    return n


async def settle(hub, quiet=0.25, timeout=8.0):
    """Wait until the trace has been still for a moment (all callbacks are done); while a photo is still being converted keep waiting, then wait for stillness again."""
    t0 = time.monotonic()
    last, since = len(hub.trace.events), time.monotonic()
    while True:
        await asyncio.sleep(0.04)
        n = len(hub.trace.events)
        if n != last:
            last, since = n, time.monotonic()
        elif time.monotonic() - since >= quiet and photo_pending(hub) <= 0:
            return
        if time.monotonic() - t0 > timeout:
            raise TimeoutError("the Hub was not quiet within %.0f s" % timeout)
