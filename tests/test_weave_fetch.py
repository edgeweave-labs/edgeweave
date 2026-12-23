"""weave fetch：把網路上的圖片素材抓進 <app>/assets/（vibe-net-assets）。

實作在 cli/fetch.py；這裡驗它自己的防線（guard 之外的第二層）：只准 http/https、不連內網（SSRF）、
只存真的圖片（看內容不看副檔名）、單檔上限 2MB、只能寫進 <app>/assets/，並在 assets/SOURCES.md 留來源網址。
不連真的網路：位址解析用注入的 resolve，存檔用 bytes 直接驗。
"""
import importlib
import io
import shutil
import subprocess
import tempfile
import unittest
import sys
from pathlib import Path

from PIL import Image

from tests.support import ROOT

PY = sys.executable
PUBLIC = "93.184.216.34"


def _png(size=(8, 8)):
    b = io.BytesIO()
    Image.new("RGBA", size, (0, 0, 0, 255)).save(b, "PNG")
    return b.getvalue()


def _jpg():
    b = io.BytesIO()
    Image.new("RGB", (8, 8), (0, 0, 0)).save(b, "JPEG")
    return b.getvalue()


SVG = (b'<?xml version="1.0" encoding="UTF-8"?>\n'
       b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><title>X</title><path d="M0 0h24v24H0z"/></svg>')
SVG_SCRIPT = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><script>alert(1)</script><path d="M0 0h24v24H0z"/></svg>'
HTML = b"<!doctype html><html><body>not an image</body></html>"


class FetchBase(unittest.TestCase):
    def mod(self):
        try:
            return importlib.import_module("cli.fetch")
        except ImportError as e:
            self.fail("缺 cli/fetch.py（weave fetch 的實作）：%s" % e)


class CheckUrlTests(FetchBase):
    def test_public_http_and_https_pass(self):
        m = self.mod()
        pub = lambda host: [PUBLIC]  # noqa: E731
        for url in ("https://cdn.jsdelivr.net/npm/simple-icons/icons/claude.svg", "http://example.com/a.png",
                    "https://93.184.216.34/x.svg"):
            m.check_url(url, resolve=pub)

    def test_only_http_and_https(self):
        m = self.mod()
        pub = lambda host: [PUBLIC]  # noqa: E731
        for url in ("file:///etc/passwd", "ftp://example.com/a.png", "javascript:alert(1)", "data:image/png;base64,AAAA",
                    "gopher://example.com/", "//example.com/a.png", "example.com/a.png", ""):
            with self.assertRaises(m.FetchError, msg=url):
                m.check_url(url, resolve=pub)

    def test_internal_literal_addresses_are_refused(self):
        m = self.mod()
        pub = lambda host: [PUBLIC]  # noqa: E731
        for url in ("http://127.0.0.1/a.png", "http://127.8.8.8:8770/", "http://%s/a.png" % ".".join(("10", "1", "2", "3")), "http://%s/" % ".".join(("172", "16", "0", "1")),
                    "http://%s/a.svg" % ".".join(("192", "168", "1", "10")), "http://%s/" % ".".join(("100", "64", "0", "1")), "http://%s/a.png" % ".".join(("100", "101", "102", "103")),
                    "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/", "http://[::1]/a.png",
                    "http://[fd00::1]/", "http://[fe80::1]/", "http://[::ffff:127.0.0.1]/", "http://224.0.0.1/"):
            with self.assertRaises(m.FetchError, msg=url) as cm:
                m.check_url(url, resolve=pub)
            self.assertIn("內網", str(cm.exception), url)

    def test_names_that_resolve_inside_are_refused(self):
        m = self.mod()
        for addrs in (["127.0.0.1"], [".".join(("10", "0", "0", "5"))], [".".join(("100", "100", "1", "1"))], [PUBLIC, ".".join(("192", "168", "0", "2"))], ["::1"]):
            with self.assertRaises(m.FetchError, msg=addrs):
                m.check_url("https://looks-public.example/a.svg", resolve=lambda host, a=addrs: list(a))
        with self.assertRaises(m.FetchError):
            m.check_url("http://localhost/a.png", resolve=lambda host: [PUBLIC])
        with self.assertRaises(m.FetchError):
            m.check_url("http://hub.localhost/a.png", resolve=lambda host: [PUBLIC])

    def test_unresolvable_is_refused(self):
        m = self.mod()

        def boom(host):
            raise OSError("no such host")
        with self.assertRaises(m.FetchError):
            m.check_url("https://nowhere.example/a.png", resolve=boom)
        with self.assertRaises(m.FetchError):
            m.check_url("https://nowhere.example/a.png", resolve=lambda host: [])


class SaveImageTests(FetchBase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ew-fetch-", dir="/var/tmp")).resolve()
        self.assets = self.root / "foo/assets"
        self.assets.mkdir(parents=True)
        (self.root / "foo/app.toml").write_text("id = \"foo\"\n")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_png_svg_jpg_are_saved_with_source(self):
        m = self.mod()
        for name, data in (("logo.png", _png()), ("logo.svg", SVG), ("photo.jpg", _jpg())):
            url = "https://cdn.example/" + name
            m.save_image(data, self.assets / name, source=url)
            self.assertEqual((self.assets / name).read_bytes(), data)
            src = (self.assets / "SOURCES.md").read_text(encoding="utf-8")
            self.assertTrue(any(name in line and url in line for line in src.splitlines()), src)

    def test_not_an_image_is_refused(self):
        m = self.mod()
        for name, data in (("page.png", HTML), ("page.svg", HTML), ("x.png", b"\x00\x01garbage"), ("s.svg", SVG_SCRIPT)):
            with self.assertRaises(m.FetchError, msg=name):
                m.save_image(data, self.assets / name, source="https://cdn.example/" + name)
            self.assertFalse((self.assets / name).exists(), name)

    def test_content_decides_not_the_extension(self):
        m = self.mod()
        with self.assertRaises(m.FetchError):
            m.save_image(_png(), self.assets / "logo.svg", source="https://cdn.example/logo.svg")
        with self.assertRaises(m.FetchError):
            m.save_image(SVG, self.assets / "logo.png", source="https://cdn.example/logo.png")
        self.assertEqual(list(self.assets.iterdir()), [])

    def test_too_big_is_refused(self):
        m = self.mod()
        big = _png() + b"\x00" * (2 * 1024 * 1024)
        with self.assertRaises(m.FetchError):
            m.save_image(big, self.assets / "big.png", source="https://cdn.example/big.png")
        self.assertFalse((self.assets / "big.png").exists())

    def test_only_inside_an_apps_assets_folder(self):
        m = self.mod()
        (self.root / "out").mkdir()
        (self.root / "not-an-app/assets").mkdir(parents=True)
        for out in (self.root / "foo/main.png", self.assets / ".." / "x.png", self.root / "out/x.png",
                    self.assets / "sub/../../x.png", Path("/var/tmp/ew-fetch-escape.png"),
                    self.root / "not-an-app/assets/x.png"):          # a folder without app.toml is not an app
            with self.assertRaises(m.FetchError, msg=str(out)):
                m.save_image(_png(), out, source="https://cdn.example/x.png")
            self.assertFalse(Path(out).exists(), out)


class FetchCliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ew-fetch-cli-", dir="/var/tmp")).resolve()
        (self.root / "foo/assets").mkdir(parents=True)
        (self.root / "foo/app.toml").write_text("id = \"foo\"\n")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_weave(self, *args):
        return subprocess.run([PY, str(ROOT / "bin/weave"), *args], cwd=self.root, capture_output=True, text=True, timeout=60)

    def test_help_lists_fetch(self):
        r = self.run_weave("fetch", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_internal_url_is_refused_before_any_write(self):
        out = self.root / "foo/assets/x.png"
        r = self.run_weave("fetch", "http://127.0.0.1:9/x.png", "-o", str(out))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("內網", r.stdout + r.stderr)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
