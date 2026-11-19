"""hub.molt_release：版號規則和 Molt ota_version.hpp 同步，只認 GitHub release。"""
import json
import tempfile
import unittest
from pathlib import Path

from hub.molt_release import (MoltReleaseError, compare_versions, fetch_release, is_newer, pick_asset,
                              publish_from_github, should_update)


class VersionTests(unittest.TestCase):
    def test_equal(self):
        self.assertEqual(compare_versions("1.2.3", "1.2.3"), 0)
        self.assertFalse(is_newer("1.2.3", "1.2.3"))

    def test_leading_v_and_suffix_tolerated(self):
        self.assertEqual(compare_versions("v1.2.3", "1.2.3"), 0)
        self.assertEqual(compare_versions("1.2.3-rc1", "1.2.3"), 0)
        self.assertFalse(is_newer("v1.2.3", "1.2.3"))

    def test_missing_components_count_as_zero(self):
        self.assertEqual(compare_versions("1.2", "1.2.0"), 0)
        self.assertFalse(is_newer("1.2", "1.2.0"))

    def test_fourth_component_is_invisible(self):
        self.assertEqual(compare_versions("1.2.3.4", "1.2.3.9"), 0)
        self.assertFalse(is_newer("1.2.3.9", "1.2.3.4"))

    def test_strictly_newer(self):
        self.assertTrue(is_newer("1.2.4", "1.2.3"))
        self.assertTrue(is_newer("1.3.0", "1.2.9"))
        self.assertTrue(is_newer("2.0.0", "1.9.9"))
        self.assertTrue(compare_versions("1.2.4", "1.2.3") > 0)
        self.assertTrue(compare_versions("1.2.3", "1.2.4") < 0)

    def test_unparseable_never_counts_as_newer(self):
        self.assertFalse(is_newer("abc", "1.2.3"))        # 候選看不懂
        self.assertFalse(is_newer("1.2.3", "git-97342cc"))  # 跑的是開發版
        self.assertFalse(is_newer("", "1.2.3"))
        self.assertFalse(is_newer("1.2.3", ""))

    def test_should_update_matrix(self):
        self.assertTrue(should_update("1.2.3", "v1.2.4"))    # 明確比較新才推
        self.assertFalse(should_update("1.2.4", "1.2.4"))     # 一樣不推
        self.assertFalse(should_update("1.2.5", "1.2.4"))     # 裝置比較新也不推（不降版）
        self.assertFalse(should_update("git-97342cc", "1.2.4"))  # 開發版不推


RELEASE_JSON = json.dumps({
    "tag_name": "v0.2.0",
    "assets": [
        {"name": "edgeweave_epd154g.bin", "size": 4},
        {"name": "notes.txt", "size": 10},
    ],
})


class GithubTests(unittest.TestCase):
    def fake_runner(self, payload):
        def run(args):
            if args[0] == "api":
                return payload
            if args[0] == "download":
                return b"ABCD"
            raise AssertionError(args)
        return run

    def test_fetch_latest_and_pick_bin(self):
        rel = fetch_release("edgeweave-labs/edgeweave", runner=self.fake_runner(RELEASE_JSON))
        self.assertEqual(rel["tag"], "v0.2.0")
        self.assertEqual(pick_asset(rel)["name"], "edgeweave_epd154g.bin")

    def test_fetch_specific_tag(self):
        seen = []

        def run(args):
            seen.append(args)
            return RELEASE_JSON
        fetch_release("edgeweave-labs/edgeweave", tag="v0.1.0", runner=run)
        self.assertIn("releases/tags/v0.1.0", seen[0][1])

    def test_no_matching_asset_is_an_error_not_a_guess(self):
        rel = fetch_release("edgeweave-labs/edgeweave", runner=self.fake_runner(RELEASE_JSON))
        with self.assertRaises(MoltReleaseError):
            pick_asset(rel, suffix=".elf")

    def test_publish_from_github_writes_latest_json(self):
        with tempfile.TemporaryDirectory() as d:
            meta = publish_from_github("edgeweave-labs/edgeweave", d, "waveshare-esp32-s3-epaper-1.54g",
                                       runner=self.fake_runner(RELEASE_JSON))
            self.assertEqual(meta["version"], "v0.2.0")
            self.assertEqual(meta["size"], 4)
            self.assertEqual(meta["board"], "waveshare-esp32-s3-epaper-1.54g")
            disk = json.loads((Path(d) / "firmware" / "latest-waveshare-esp32-s3-epaper-1.54g.json").read_text())
            self.assertEqual(disk["sha256"], meta["sha256"])
            self.assertTrue((Path(d) / "firmware" / disk["file"]).exists())

    def test_size_mismatch_is_rejected(self):
        bad = json.dumps({"tag_name": "v0.2.0",
                          "assets": [{"name": "edgeweave_epd154g.bin", "size": 999}]})
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(MoltReleaseError):
                publish_from_github("edgeweave-labs/edgeweave", d, "waveshare-esp32-s3-epaper-1.54g",
                                    runner=self.fake_runner(bad))


if __name__ == "__main__":
    unittest.main()
