"""Draw the pictures that a shared level shows in WhatsApp, with the code the page itself uses: web/js/picture.js.

Run it again when the name of the site, its logo or the medals change:  python ops/level_pictures.py
It needs Chrome (or CHROME=/path/to/chromium) and writes web/share/level-1.png to level-50.png."""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web" / "share"
MOST = 300_000  # bytes; WhatsApp shows no preview for a large picture
PAGE = """<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/web/style.css">
<style>html, body { margin: 0; background: #fff } .logo { position: absolute; visibility: hidden } canvas { display: block }</style>
<script type="module">
import HELP from "/web/text/en/help.js";
import { addText } from "/web/js/text.js";
import { levelPicture } from "/web/js/picture.js";
import { levelLook } from "/web/js/reward.js";
addText(HELP);
const shell = new DOMParser().parseFromString(await (await fetch("/web/shell.html")).text(), "text/html");
document.body.append(document.adoptNode(shell.querySelector(".logo")));
document.body.append(await levelPicture(levelLook(Number(location.search.slice(1))), false));
</script><body>"""


class Files(SimpleHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/draw?"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE.encode())
        elif self.path.startswith("/web/"):  # nothing else of this folder is served
            super().do_GET()
        else:
            self.send_error(404)

    def log_message(self, format: str, *args: object) -> None:
        pass


def main() -> None:
    chrome = os.environ.get("CHROME") or next(filter(None, map(shutil.which, ("google-chrome-stable", "google-chrome", "chromium"))), None)
    if not chrome:
        sys.exit("Install Chrome or Chromium first, or set CHROME.")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Files, directory=str(ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as profile:
        for level in range(1, 51):
            picture = OUT / f"level-{level}.png"
            picture.unlink(missing_ok=True)
            subprocess.run([chrome, "--headless", f"--user-data-dir={profile}", "--window-size=1200,630", "--hide-scrollbars",
                            "--force-device-scale-factor=1", "--virtual-time-budget=5000", f"--screenshot={picture}",
                            f"http://127.0.0.1:{server.server_port}/draw?{level}"], check=True, capture_output=True, timeout=60)
            if not 5_000 < picture.stat().st_size < MOST:  # an empty page is smaller
                sys.exit(f"{picture} has {picture.stat().st_size} bytes: something went wrong.")
    print(f"50 pictures in {OUT}")


if __name__ == "__main__":
    main()
