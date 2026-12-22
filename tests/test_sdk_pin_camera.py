"""The SDK pin (the gitlink deps/edgeweave-sdk) carries the camera: camera.still, its permission class `camera` and the firmware behind it.

Reads what the commit that the platform records holds, not which commits came before it: the SDK's history can be written again, and what a device can do is in the files."""
import subprocess
import tomllib
import unittest

from tests.paths import ROOT

SDK = ROOT / "deps" / "edgeweave-sdk"


def _git(*args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def pinned_sha():
    out = _git("ls-files", "-s", "deps/edgeweave-sdk").stdout.split()
    return out[1] if len(out) >= 2 and out[0] == "160000" else None


class SdkPinCarriesCamera(unittest.TestCase):
    def pinned(self, path):
        """The text of a file of the SDK in the commit the platform records."""
        pin = pinned_sha()
        self.assertIsNotNone(pin, "deps/edgeweave-sdk is not recorded as a gitlink")
        r = _git("show", "%s:%s" % (pin, path), cwd=SDK)
        self.assertEqual(r.returncode, 0, "the SDK pin %s has no %s (%s)" % (pin[:7], path, r.stderr.strip()))
        return r.stdout

    def test_the_checked_out_sdk_is_the_recorded_pin(self):
        head = _git("rev-parse", "HEAD", cwd=SDK).stdout.strip()
        self.assertEqual(head, pinned_sha(), "deps/edgeweave-sdk is checked out at a commit other than the one the platform records")

    def test_the_contract_of_the_pin_has_the_camera(self):
        raw = tomllib.loads(self.pinned("contract/capabilities.toml"))
        self.assertIn("camera", raw.get("permissions", {}))
        self.assertEqual(raw.get("capability", {}).get("camera.still", {}).get("permission"), "camera")
        self.assertLessEqual({"take", "get", "cancel"}, set(raw["capability"]["camera.still"]["methods"]))

    def test_the_firmware_of_the_pin_has_the_camera(self):
        gate = tomllib.loads(self.pinned("firmware/ew_system/CAPGATE.toml"))["capability"]
        self.assertIn("camera_still.c", gate.get("camera.still", {}).get("sources", []))
        self.assertIn("ew_prov_camera", self.pinned("firmware/ew_system/camera_still.c"))


if __name__ == "__main__":
    unittest.main()
