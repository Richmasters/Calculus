"""Opens a separate, clean browser window for signing in, and reads the YouTube cookies from that window.

It uses the Chrome (or similar) already installed, with a temporary profile that is deleted afterwards.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import websocket

from browser_signin import youtube_cookie
from importer import ImportProblem

NEXT = "https://www.youtube.com/signin?action_handle_signin=true&app=desktop&next=" + quote("https://music.youtube.com/", safe="")
SIGN_IN_URL = "https://accounts.google.com/ServiceLogin?service=youtube&continue=" + quote(NEXT, safe="")

MAC_APPS = ["Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium", "Vivaldi"]
WINDOWS_APPS = [r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe",
                r"BraveSoftware\Brave-Browser\Application\brave.exe"]
LINUX_APPS = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"]


def find_browser():
    if os.environ.get("PLAYLIST_IMPORTER_BROWSER"):
        return os.environ["PLAYLIST_IMPORTER_BROWSER"]
    if sys.platform == "darwin":
        places = [folder / f"{name}.app/Contents/MacOS/{name}"
                  for name in MAC_APPS for folder in (Path("/Applications"), Path.home() / "Applications")]
    elif sys.platform == "win32":
        folders = [os.environ[v] for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if os.environ.get(v)]
        places = [Path(folder) / name for name in WINDOWS_APPS for folder in folders]
    else:
        places = [Path(p) for p in map(shutil.which, LINUX_APPS) if p]
    for place in places:
        if place.exists():
            return str(place)
    raise ImportProblem("This needs Google Chrome. Install it from google.com/chrome, then press Sign in again.")


class SignInWindow:
    def __init__(self, url=SIGN_IN_URL, extra_args=()):
        browser = find_browser()
        self.folder = tempfile.mkdtemp(prefix="playlist-importer-")
        try:
            self.process = subprocess.Popen(
                [browser, f"--user-data-dir={self.folder}", "--remote-debugging-port=0", "--no-first-run",
                 "--no-default-browser-check", "--window-size=900,800", *extra_args, url],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            shutil.rmtree(self.folder, ignore_errors=True)
            raise ImportProblem("Couldn't open the sign-in window.") from None

    def _ask(self, method):
        """One question to the browser. None while it's starting or once it has gone."""
        try:
            port, path = (Path(self.folder) / "DevToolsActivePort").read_text().split()
            ws = websocket.create_connection(f"ws://127.0.0.1:{port}{path}", timeout=5, suppress_origin=True,
                                             http_no_proxy=["127.0.0.1"])
            try:
                ws.send(json.dumps({"id": 1, "method": method}))
                while True:
                    reply = json.loads(ws.recv())
                    if reply.get("id") == 1:
                        return reply.get("result")
            finally:
                ws.close()
        except (OSError, ValueError, websocket.WebSocketException):
            return None

    def is_open(self):
        if self.process.poll() is not None:
            return False
        targets = self._ask("Target.getTargets")  # on a Mac the app keeps running after its window is closed
        return targets is None or any(t["type"] == "page" for t in targets["targetInfos"])

    def cookie(self):
        """The YouTube Cookie header, or None if not signed in yet."""
        reply = self._ask("Storage.getCookies")
        return youtube_cookie(SimpleNamespace(**c) for c in reply["cookies"]) if reply else None

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        for _ in range(5):  # helper processes may still be writing for a moment
            shutil.rmtree(self.folder, ignore_errors=True)
            if not Path(self.folder).exists():
                break
            time.sleep(0.2)
