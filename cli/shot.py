"""Read a screen back from a device (display.scene.snapshot) and check that the picture is what it claims to be. Shared by `weave shot` and `weave device diagnose`."""
from cli import imaging


def screens(node, cap=None):
    """The screens of a device in the directory; `cap` picks one by its id."""
    return [x for x in node["caps"] if x["kind"] == "display.scene" and cap in (None, x["id"])]


async def read_back(c, node, cap_id, timeout=None):
    """The device's answer: size, palette, pixels, sha256 and the identity it was read under."""
    return await c.rpc(node["node_id"], cap_id, "snapshot", {}, **({"timeout": timeout} if timeout else {}))


def save(s, node, out):
    """Write the picture to `out` (PNG). Returns the evidence: who it came from, whether that is the device of the directory (`same_device`), whether the pixels match their hash (`sha256_verified`)."""
    imaging.save_png(str(out), s["width"], s["height"], s["palette"], s["pixels"])
    return {"node": node["name"], "node_id": "0x%016x" % s["node_id"], "boot_id": s["boot_id"], "directory_boot_id": node["boot_id"], "sha256": s["sha256"],
            "sha256_verified": imaging.sha256(s["pixels"]) == s["sha256"], "same_device": (s["boot_id"], s["node_id"]) == (node["boot_id"], node["node_id"]),
            "width": s["width"], "height": s["height"], "png": str(out), "source": "read back from the device just now (display.scene.snapshot)"}
