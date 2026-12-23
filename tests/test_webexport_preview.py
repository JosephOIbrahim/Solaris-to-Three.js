"""The folder server behind Preview: standard library only, one folder, this machine only.

    python -m unittest tests.test_webexport_preview -v
"""
import http.client
import os
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from webexport import preview  # noqa: E402


class PreviewServer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(preview.stop_all)
        self.folder = Path(tmp.name) / "web export"
        (self.folder / "lib").mkdir(parents=True)
        (self.folder / "my shot.html").write_text("page")
        (self.folder / "my shot.glb").write_bytes(b"glTF")
        (self.folder / "lib" / "a.js").write_text("export {}")
        (self.folder / "scene.hip").write_text("private")
        (Path(tmp.name) / "outside.js").write_text("private")

    def get(self, path, host=None):
        address = urlsplit(preview.page_url(self.folder)).netloc
        conn = http.client.HTTPConnection(address, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", path, headers={"Host": host or address})
        reply = conn.getresponse()
        return reply.status, reply.getheader("Content-Type"), reply.read()

    def test_the_page_and_its_modules_are_served_with_types_a_browser_accepts(self):
        url = preview.page_url(self.folder)
        self.assertTrue(url.startswith("http://127.0.0.1:") and url.endswith("/my%20shot.html"), url)
        self.assertEqual(self.get("/my%20shot.html")[2], b"page")
        self.assertEqual(self.get("/lib/a.js")[:2], (200, "text/javascript"))

    def test_nothing_else_is_served(self):
        for path in ("/scene.hip", "/", "/lib/", "/../outside.js", "/%2e%2e/outside.js"):
            self.assertEqual(self.get(path)[0], 404, path)
        self.assertEqual(self.get("/lib/a.js", host="example.com")[0], 404)

    def test_one_server_per_folder_and_the_newest_page_wins(self):
        first = urlsplit(preview.page_url(self.folder)).netloc
        (self.folder / "b.html").write_text("b")
        self.assertIn("my%20shot", preview.page_url(self.folder))  # no b.glb: not an export
        (self.folder / "b.glb").write_bytes(b"glTF")
        os.utime(self.folder / "my shot.html", (1, 1))
        self.assertEqual(urlsplit(preview.page_url(self.folder))[1:3], (first, "/b.html"))

    def test_no_export_no_address(self):
        self.assertIsNone(preview.page_url(self.folder / "lib"))
        self.assertIsNone(preview.page_url(self.folder / "nowhere"))


if __name__ == "__main__":
    unittest.main()
