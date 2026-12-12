#!/usr/bin/env python3
"""Throwaway local server for the delete-account prototype.

Run from this folder:
    python3 serve.py

Then open:
    http://localhost:8099/delete-account
"""

import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = 8099


class PrototypeHandler(SimpleHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        if self.path in ("/delete-account", "/delete-account/"):
            self.path = "/index.html"
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args: object) -> None:
        # Keep the terminal quiet; the browser is the test surface.
        pass


if __name__ == "__main__":
    os.chdir(ROOT)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), PrototypeHandler)
    print(f"Prototype: http://localhost:{PORT}/delete-account")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
