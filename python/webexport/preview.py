"""Serve one exported folder on this machine, so its three.js page opens from wherever it was written.

    url = page_url("D:/shots/hero/web_export")   # http://127.0.0.1:<port>/hero.html, or None

The page a glTF export writes is a plain static site: it needs a web server and nothing else, so this
runs on the standard library, inside Houdini, with no Node.js and no repo folder. Only this machine can
reach it, only web files in the folder are served, and it stops when Houdini closes.

The Hydra viewer is another thing: it needs server/serve.mjs and an export under stages/.
"""
from __future__ import annotations

from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from urllib.parse import quote, unquote, urlsplit

# Set here, not read from the system: Windows often maps .js to text/plain, and then no module loads.
TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".glb": "model/gltf-binary",
    ".hdr": "application/octet-stream", ".exr": "application/octet-stream", ".png": "image/png",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
}

_servers: dict[Path, ThreadingHTTPServer] = {}


class _Handler(SimpleHTTPRequestHandler):
    def send_head(self):
        host = self.headers.get("Host", "")
        name = Path(unquote(urlsplit(self.path).path))
        if host != f"127.0.0.1:{self.server.server_port}" or name.suffix.lower() not in TYPES:
            self.send_error(HTTPStatus.NOT_FOUND)
            return None
        return super().send_head()

    def guess_type(self, path):
        return TYPES.get(Path(path).suffix.lower(), "application/octet-stream")

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")  # the next export has the same file names
        super().end_headers()

    def log_message(self, *_args):
        pass  # Houdini opens a console window for anything printed


def find_page(folder) -> Path | None:
    """The newest page in the folder that has its .glb beside it."""
    folder = Path(folder)
    if not folder.is_dir():
        return None
    pages = [p for p in folder.glob("*.html") if p.with_suffix(".glb").is_file()]
    return max(pages, key=lambda p: p.stat().st_mtime, default=None)


def page_url(folder) -> str | None:
    """The address of the folder's page, starting a server for the folder if it has none yet."""
    page = find_page(folder)
    if page is None:
        return None
    root = page.parent.resolve()
    server = _servers.get(root)
    if server is None:
        def handler(*args, **kwargs):
            return _Handler(*args, directory=str(root), **kwargs)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, name="webexport-preview", daemon=True).start()
        _servers[root] = server
    return f"http://127.0.0.1:{server.server_port}/{quote(page.name)}"


def stop_all() -> None:
    while _servers:
        _root, server = _servers.popitem()
        server.shutdown()
        server.server_close()
