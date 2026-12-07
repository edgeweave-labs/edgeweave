"""The Hub's device permission classes have one owner: the device firmware's EW_PERM_* (SDK firmware/ew_system/ew_sys_priv.h).

hub/appinstall.py used to write the list by hand (net, notify, control, overlay, mic), so a class the SDK added (speaker, camera) was refused at install
(`permissions: camera must be one of ...`) and an app that takes pictures was never asked about `camera`. These fail on the hand-written list."""
import re
import unittest

import contract
from hub import appinstall
from hub.appinstall import AppInstaller
from sdk_path import SDK_ROOT

HEADER = SDK_ROOT / "firmware" / "ew_system" / "ew_sys_priv.h"
NOT_CLASSES = {"AUTO", "ASK", "DENY", "COUNT"}


def device_classes():
    """The classes of the device, in the order of their numbers (EW_PERM_NET 0, ...)."""
    found = re.findall(r"^#define\s+EW_PERM_([A-Z]+)\s+(\d+)", HEADER.read_text(encoding="utf-8"), re.M)
    return [n.lower() for n, v in sorted(found, key=lambda x: int(x[1])) if n not in NOT_CLASSES]


def store(node_kinds):
    s = object.__new__(AppInstaller)
    s.c = contract.load()
    s._node_kinds = lambda name: set(node_kinds)
    s._local_kinds = lambda: {k for k, cap in s.c["capabilities"].items() if cap.get("local")}
    return s


def spec(*kinds):
    return {"needs": {"n%d" % i: {"kind": k} for i, k in enumerate(kinds)}}


class HubPermissionClasses(unittest.TestCase):
    def test_the_hub_list_is_the_device_list(self):
        self.assertIn("camera", device_classes(), "the pinned SDK has no EW_PERM_CAMERA")
        self.assertEqual(list(appinstall.PERMISSION_CLASSES), device_classes())

    def test_install_accepts_every_device_class(self):
        s = store(())
        perms = {c: "ask" for c in device_classes()}
        try:
            out = s._clean_permissions(perms)
        except ValueError as e:
            self.fail("install refused a class the device has: %s" % e)
        self.assertEqual(out, perms)

    def test_an_unknown_class_is_still_refused(self):
        with self.assertRaises(ValueError):
            store(())._clean_permissions({"root": "auto"})

    def test_an_app_that_takes_pictures_uses_camera(self):
        self.assertIn("camera", store({"camera.still"}).permissions_used(spec("camera.still"), "dev"))

    def test_an_app_that_plays_sound_uses_speaker(self):
        self.assertIn("speaker", store({"audio.speaker"}).permissions_used(spec("audio.speaker"), "dev"))

    def test_the_old_classes_are_unchanged(self):
        self.assertEqual(store(()).permissions_used(spec("net.http", "sys.notify"), "dev"), ["net", "notify"])


if __name__ == "__main__":
    unittest.main()
