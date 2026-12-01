"""hub.serial: 工作台收到一段序列埠當機文字，交給 Hub 解。Hub 只轉呼 crashdecode.decode_idf_panic，不找 ELF、不寫任何紀錄。

線上介面：契約能力 `hub.serial`（RPC 到 Hub，cap＝serial），方法 decode（permission read，參數 text）。
"""
import asyncio

from hub import crashdecode
from link import message as M

FAIL = {"state": "failed", "app": None, "elf": None, "addrs": [], "frames": []}


def decode(text, firmware_dir=None):
    """文字 → decode_idf_panic 的結果（原樣）。"""
    return crashdecode.decode_idf_panic(firmware_dir, text)


class SerialDecode:
    kind = "hub.serial"
    bindable = False

    def __init__(self, hub, control, firmware_dir):
        self.hub = hub
        self.c = control.c
        self.ck = control.ck
        self.firmware_dir = firmware_dir
        self._tasks = set()

    def handle_rpc(self, ep, req):
        h = self.hub
        mdef = self.c["capabilities"]["hub.serial"]["methods"].get(req["method"])
        err, args = None, {}
        if req["cap"] != "serial":
            err = "no_such_capability: the Hub's capability for serial text is called serial, not %s" % req["cap"]
        elif mdef is None:
            err = "no_such_method: hub.serial has no method %s" % req["method"]
        else:
            try:
                args = self.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None and h.policy.decide("read")[0] != "allow":
            err = "permission_denied: %s" % self.c["permissions"]["read"]
        if err is not None:
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error=err)
            return M.ACK_ACCEPTED
        task = asyncio.ensure_future(self._run(ep, req, args))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return M.ACK_ACCEPTED

    async def _run(self, ep, req, args):
        h = self.hub
        try:
            out = await asyncio.get_running_loop().run_in_executor(None, decode, args["text"], self.firmware_dir)
            h._send_reply(ep.node_id, req["id"], h.hub_id, True, out)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error="internal: %s: %s" % (type(e).__name__, e))
