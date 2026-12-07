"""The SDK pin (the gitlink deps/edgeweave-sdk) carries the camera (and keeps the audio streaming it already had): camera.still and the permission class `camera` (SDK 48453a5, 0a145a9).

Reads the gitlink the platform records (the index, which is what a commit pins) and asks the SDK checkout whether that commit contains the camera merge;
then reads the contract of the pinned SDK. Both fail while the pin is 8af0eec (before the camera)."""
import subprocess
import tomllib
import unittest

from tests.paths import ROOT

SDK = ROOT / "deps" / "edgeweave-sdk"
CAMERA_MERGE = "48453a5"        # Merge 306fdb9 (sense.motion) into integration/metalio-v0.3: brings 0a145a9 camera.still
AUDIO_STREAM = "1bbe6f2"        # Merge feat/aipassport-audio-stream: lite streaming dispatch (audio.mic read, audio.speaker chunk); tests/test_audio_stream.py needs it
CAMERA_KIND = "0a145a9"         # camera.still: one JPEG picture from a board camera (permission class camera)


def _git(*args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def pinned_sha():
    out = _git("ls-files", "-s", "deps/edgeweave-sdk").stdout.split()
    return out[1] if len(out) >= 2 and out[0] == "160000" else None


class SdkPinCarriesCamera(unittest.TestCase):
    def test_the_recorded_pin_contains_the_camera_commits(self):
        pin = pinned_sha()
        self.assertIsNotNone(pin, "deps/edgeweave-sdk is not recorded as a gitlink")
        for c in (CAMERA_MERGE, CAMERA_KIND, AUDIO_STREAM):
            r = _git("merge-base", "--is-ancestor", c, pin, cwd=SDK)
            self.assertEqual(r.returncode, 0, "the SDK pin %s does not contain %s (%s)" % (pin[:7], c, r.stderr.strip()))

    def test_the_checked_out_sdk_is_the_recorded_pin(self):
        head = _git("rev-parse", "HEAD", cwd=SDK).stdout.strip()
        self.assertEqual(head, pinned_sha(), "deps/edgeweave-sdk is checked out at a commit other than the one the platform records")

    def test_the_pinned_contract_has_the_camera(self):
        with open(SDK / "contract" / "capabilities.toml", "rb") as f:
            raw = tomllib.load(f)
        self.assertIn("camera", raw.get("permissions", {}))
        self.assertIn("camera.still", raw.get("capability", {}))
        self.assertEqual(raw["capability"]["camera.still"].get("permission"), "camera")

    def test_the_pinned_contract_keeps_the_audio_stream_methods(self):
        with open(SDK / "contract" / "capabilities.toml", "rb") as f:
            cap = tomllib.load(f)["capability"]
        self.assertIn("read", cap["audio.mic"]["methods"])
        self.assertIn("chunk", cap["audio.speaker"]["methods"])


if __name__ == "__main__":
    unittest.main()
