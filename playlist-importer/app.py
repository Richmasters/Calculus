#!/usr/bin/env python3
"""Playlist Importer: a small local web app that copies playlists from CSV into YouTube Music."""

import base64
import csv
import io
import json
import os
import signal
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicError
from ytmusicapi.helpers import initialize_headers

import browser_signin
import importer
from importer import ImportProblem
from signin_window import SignInWindow

HERE = Path(__file__).parent
STATE_FILE = Path(os.environ.get("PLAYLIST_IMPORTER_HOME", Path.home() / ".playlist-importer")) / "progress.json"
BUNDLE = HERE / "playlists.json"  # optional: playlists with their songs already found
PORT = int(os.environ.get("PORT", 8770))
BATCH = 50
SIGN_IN_MINUTES = 10
MAX_BODY = 60_000_000


def make_client(headers=None):
    return YTMusic({**initialize_headers(), **headers} if headers else None)


class App:
    """All state. Songs and playlist ids are saved to disk; the sign-in only lives in memory."""

    def __init__(self):
        self.lock = threading.RLock()
        self.playlists = []
        self.job = None  # "match" or "import" while running
        self.message = ""
        self.error = ""
        self.stop = threading.Event()
        self.client = None
        self.account = None
        self.accounts = []  # (client, name, handle) to choose from
        self.window = None
        self.signing_in = False
        if STATE_FILE.exists():
            try:
                self.playlists = json.loads(STATE_FILE.read_text("utf-8"))
            except (ValueError, OSError):
                STATE_FILE.replace(STATE_FILE.with_suffix(".damaged.json"))
                self.error = "Saved progress couldn't be read, so it was set aside."

    def save(self):
        with self.lock:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            temp = STATE_FILE.with_suffix(".tmp")
            temp.write_text(json.dumps(self.playlists, ensure_ascii=False), "utf-8")
            temp.replace(STATE_FILE)

    def load_bundle(self):
        """Use the songs found in advance, unless the saved list no longer has anything to look for."""
        if not BUNDLE.exists():
            return
        bundle = json.loads(BUNDLE.read_text("utf-8"))
        with self.lock:
            if self.playlists and not any(t["status"] == "waiting" for p in self.playlists for t in p["tracks"]):
                return
            if any(p["id"] for p in self.playlists):  # keep playlists that already exist on YouTube Music
                key = lambda t: (t["title"], t["artist"], t["album"])
                known = {key(t): t for p in bundle for t in p["tracks"]}
                for p in self.playlists:
                    for t in p["tracks"]:
                        if t["status"] == "waiting" and key(t) in known:
                            t.update({k: known[key(t)][k] for k in ("status", "video_id", "candidates")})
                    p["selected"] = True
            else:
                self.playlists = bundle
            self.save()

    # ----- reading -----

    def summary(self):
        with self.lock:
            rows = []
            for p in self.playlists:
                tracks = p["tracks"]
                count = lambda s: sum(t["status"] == s for t in tracks)
                rows.append({
                    "name": p["name"], "id": p["id"], "selected": p["selected"], "total": len(tracks),
                    "waiting": count("waiting"), "ready": count("ready"), "check": count("check"),
                    "missing": count("missing"), "skipped": count("skipped"), "added": count("added"),
                })
            return {"playlists": rows, "job": self.job, "message": self.message,
                    "error": self.error, "account": self.account, "signing_in": self.signing_in,
                    "accounts": [{"name": name, "handle": handle} for _, name, handle in self.accounts]}

    def missing_csv(self):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["Playlist name", "Track name", "Artist name", "Album"])
        with self.lock:
            for p in self.playlists:
                for t in p["tracks"]:
                    if t["status"] in ("missing", "check", "skipped"):
                        writer.writerow([p["name"], t["title"], t["artist"], t["album"]])
        return out.getvalue()

    # ----- editing -----

    def idle(self):
        if self.job:
            raise ImportProblem("Please wait for the current step to finish, or pause it.")

    def load(self, playlists):
        with self.lock:
            self.idle()
            self.playlists = [{
                "name": p["name"], "id": None, "selected": True,
                "tracks": [{**t, "status": "ready" if t["video_id"] else "waiting", "candidates": []}
                           for t in p["tracks"]],
            } for p in playlists]
            self.message = self.error = ""
            self.save()

    def choose(self, playlist, track, video_id):
        with self.lock:
            self.idle()
            t = self.playlists[playlist]["tracks"][track]
            if t["status"] == "added":
                raise ImportProblem("That song is already in your playlist.")
            if not video_id:
                t.update(video_id=None, status="skipped")
            else:
                parsed = importer.parse_video_id(video_id)
                if not parsed:
                    raise ImportProblem("That isn't a YouTube or YouTube Music song link.")
                t.update(video_id=parsed, status="ready")
            self.save()

    def accept_guesses(self, playlist):
        with self.lock:
            self.idle()
            for t in self.playlists[playlist]["tracks"]:
                if t["status"] == "check" and t["candidates"]:
                    t.update(video_id=t["candidates"][0]["video_id"], status="ready")
            self.save()

    def select(self, playlist, selected):
        with self.lock:
            self.idle()
            for p in self.playlists if playlist is None else [self.playlists[playlist]]:
                p["selected"] = bool(selected)
            self.save()

    def sign_in(self, text):
        self.idle()
        client = make_client(importer.parse_signin(text))
        try:
            account = client.get_account_info()["accountName"]
        except requests.RequestException:
            raise ImportProblem("Couldn't reach YouTube Music. Check your internet connection.") from None
        except Exception:
            raise ImportProblem("YouTube Music didn't accept that sign-in. Please copy a fresh request.") from None
        with self.lock:
            self.client, self.account = client, account

    def open_window(self):
        with self.lock:
            self.sign_out()
            window = self.window = SignInWindow()
            self.signing_in, self.error, self.message = True, "", ""
        threading.Thread(target=self._wait_for_sign_in, args=(window,), daemon=True).start()

    def _wait_for_sign_in(self, window):
        error = "Signing in took too long. Press Sign in to try again."
        deadline = time.time() + SIGN_IN_MINUTES * 60
        while time.time() < deadline and self.window is window:
            time.sleep(1)
            if not window.is_open():
                error = "The sign-in window was closed before you finished. Press Sign in to try again."
                break
            cookie = window.cookie()
            if not cookie:
                continue
            client = make_client({"cookie": cookie, "authorization": "SAPISIDHASH", "x-goog-authuser": "0",
                                  "origin": "https://music.youtube.com"})
            try:
                info = client.get_account_info()
            except Exception:  # still part way through signing in
                time.sleep(2)
                continue
            with self.lock:
                if self.window is window:
                    self.client = client
                    self.account = " ".join(filter(None, (info["accountName"], info.get("channelHandle"))))
                    self.signing_in = False
            return
        with self.lock:
            if self.window is window:
                self.window, self.signing_in, self.error = None, False, error
        window.close()

    def _refresh_sign_in(self):
        """Google renews its cookies every few minutes, so take the latest from the window while it's open."""
        cookie = self.window and self.window.cookie()
        if cookie:
            self.client.base_headers["cookie"] = cookie

    def find_accounts(self, browser):
        """Every Google account signed in to that browser. Connects at once if there is only one."""
        self.idle()
        accounts = []
        for cookie in browser_signin.signins(browser):
            for number in range(5):
                client = make_client({"cookie": cookie, "authorization": "SAPISIDHASH", "x-goog-authuser": str(number),
                                      "origin": "https://music.youtube.com"})
                try:
                    info = client.get_account_info()
                except requests.RequestException:
                    raise ImportProblem("Couldn't reach YouTube Music. Check your internet connection.") from None
                except Exception:  # no account with this number
                    break
                account = (info["accountName"], info.get("channelHandle") or "")
                if account in [a[1:] for a in accounts]:
                    break
                accounts.append((client, *account))
        if not accounts:
            raise ImportProblem("YouTube Music didn't accept that sign-in. Open music.youtube.com in that browser, "
                                "check you're signed in, then try again.")
        with self.lock:
            self.client = self.account = None
            self.accounts = accounts
            if len(accounts) == 1:
                self.use_account(0)

    def use_account(self, number):
        with self.lock:
            self.idle()
            self.client, name, handle = self.accounts[number]
            self.account = f"{name} ({handle})" if handle else name
            self.accounts = []

    def sign_out(self):
        with self.lock:
            self.idle()
            window, self.window = self.window, None
            self.client = self.account = None
            self.accounts, self.signing_in = [], False
        if window:
            window.close()

    # ----- background jobs -----

    def start(self, kind):
        with self.lock:
            self.idle()
            if kind == "import" and not self.client:
                raise ImportProblem("Connect your YouTube Music account first.")
            self.job, self.message, self.error = kind, "Starting…", ""
            self.stop.clear()
        work = self._match if kind == "match" else self._import
        threading.Thread(target=self._run, args=(work,), daemon=True).start()

    def _run(self, work):
        error = ""
        try:
            message = work()
        except ImportProblem as e:
            message, error = "", str(e)
        except requests.RequestException:
            message, error = "", "Lost the connection to YouTube Music. Your progress is saved, so you can continue."
        except Exception as e:
            print(f"{type(e).__name__}: {e}", file=sys.stderr)
            message, error = "", f"YouTube Music returned an error: {str(e)[:300]}. Your progress is saved."
        try:
            self.save()
        except OSError as e:
            error = f"Couldn't save progress: {e}"
        with self.lock:
            self.job, self.message, self.error = None, message, error

    def _retry(self, call):
        for wait in (2, 6, 15, None):
            try:
                return call()
            except (requests.RequestException, YTMusicError):
                if wait is None or self.stop.wait(wait):
                    raise

    def _match(self):
        yt = make_client()
        todo = [t for p in self.playlists if p["selected"]
                for t in p["tracks"] if t["status"] == "waiting"]
        seen = {}
        for n, t in enumerate(todo):
            if self.stop.is_set():
                return "Paused."
            self.message = f"Finding song {n + 1} of {len(todo)}: {t['title']}"
            key = (t["title"], t["artist"], t["album"], t["duration"])
            if key not in seen:
                seen[key] = self._retry(lambda: importer.find_song(yt, t))
                self.stop.wait(0.15)  # go easy on YouTube
            found = seen[key]
            with self.lock:
                t["candidates"] = found
                if found and found[0]["score"] >= importer.GOOD_SCORE:
                    t.update(video_id=found[0]["video_id"], status="ready")
                else:
                    t["status"] = "check" if found and found[0]["score"] >= 0.35 else "missing"
            if n % 20 == 19:
                self.save()
        return "Finished looking for your songs."

    def _import(self):
        added = 0
        for p in self.playlists:
            songs = [t for t in p["tracks"] if t["status"] == "ready"]
            if not p["selected"] or not songs:
                continue
            if self.stop.is_set():
                return "Paused."
            self._refresh_sign_in()
            if not p["id"]:
                self.message = f"Creating “{p['name']}”"
                # Not retried: a lost reply could otherwise create the playlist twice
                result = self.client.create_playlist(p["name"], "Imported from CSV", "PRIVATE")
                if not isinstance(result, str):
                    raise ImportProblem(f"YouTube Music wouldn't create “{p['name']}”.")
                p["id"] = result
                self.save()
                self.stop.wait(1)
            for start in range(0, len(songs), BATCH):
                if self.stop.is_set():
                    return "Paused."
                batch = songs[start:start + BATCH]
                self.message = f"Adding to “{p['name']}”: {start + len(batch)} of {len(songs)}"
                ids = list(dict.fromkeys(t["video_id"] for t in batch))
                # duplicates=True makes YouTube skip songs already there, so repeating a batch is safe
                result = self._retry(lambda: self.client.add_playlist_items(p["id"], ids, duplicates=True))
                if not isinstance(result, dict) or "SUCCEEDED" not in str(result.get("status")):
                    raise ImportProblem(f"YouTube Music wouldn't add songs to “{p['name']}”. Was it deleted?")
                with self.lock:
                    for t in batch:
                        t["status"] = "added"
                added += len(batch)
                self.save()
                self.stop.wait(1)
        return f"Done. {added} songs added to YouTube Music."


app = App()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, status=200, kind="application/json", extra=()):
        data = (json.dumps(body) if kind == "application/json" else body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        """Only answer our own page, not other websites open in the same browser."""
        port = self.server.server_port
        if self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return True
        self.reply({"error": "Not allowed"}, 403)
        return False

    def do_GET(self):
        if not self.local():
            return
        if self.path == "/":
            self.reply((HERE / "index.html").read_text("utf-8"), kind="text/html")
        elif self.path == "/api/state":
            self.reply(app.summary())
        elif self.path == "/api/missing.csv":
            self.reply("\ufeff" + app.missing_csv(), kind="text/csv",
                       extra=[("Content-Disposition", 'attachment; filename="songs-not-added.csv"')])
        else:
            self.reply({"error": "Not found"}, 404)

    def do_POST(self):
        if not self.local():
            return
        # A custom header can't be sent cross-site without permission we never give
        if self.headers.get("X-Playlist-Importer") != "1":
            return self.reply({"error": "Not allowed"}, 403)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ImportProblem("Those files are too big.")
            body = json.loads(self.rfile.read(length) or b"{}")
            self.reply(self.act(self.path, body))
        except ImportProblem as e:
            self.reply({"error": str(e)}, 400)
        except (KeyError, IndexError, TypeError, ValueError, csv.Error):
            self.reply({"error": "Couldn't read that."}, 400)
        except requests.RequestException:
            self.reply({"error": "Couldn't reach YouTube Music."}, 502)
        except (YTMusicError, OSError) as e:
            self.reply({"error": str(e)}, 500)

    def act(self, path, body):
        if path in ("/api/preview", "/api/load"):
            files = [(f["name"], base64.b64decode(f["data"])) for f in body["files"]]
            columns, mapping, playlists, no_songs, skipped = importer.parse_files(files, body.get("mapping"))
            if path == "/api/preview":
                return {"columns": columns, "mapping": mapping, "no_songs": no_songs, "skipped": skipped,
                        "playlists": [{"name": p["name"], "total": len(p["tracks"]), "sample": p["tracks"][:3]}
                                      for p in playlists]}
            if not playlists:
                raise ImportProblem("No songs found in that file.")
            app.load(playlists)
        elif path == "/api/tracks":
            with app.lock:
                return {"tracks": json.loads(json.dumps(app.playlists[body["playlist"]]["tracks"]))}
        elif path == "/api/choose":
            app.choose(body["playlist"], body["track"], body.get("video_id"))
        elif path == "/api/accept":
            app.accept_guesses(body["playlist"])
        elif path == "/api/select":
            app.select(body["playlist"], body["selected"])
        elif path == "/api/signin":
            app.sign_in(body["text"])
        elif path == "/api/window":
            app.open_window()
        elif path == "/api/accounts":
            app.find_accounts(body["browser"])
        elif path == "/api/account":
            app.use_account(body["number"])
        elif path == "/api/signout":
            app.sign_out()
        elif path in ("/api/match", "/api/import"):
            app.start(path.rsplit("/", 1)[1])
        elif path == "/api/pause":
            app.stop.set()
        elif path == "/api/reset":
            app.load([])
        else:
            raise ImportProblem("Unknown action.")
        return app.summary()


def main():
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        webbrowser.open(f"http://127.0.0.1:{PORT}")
        sys.exit(f"Port {PORT} is busy. The app may already be open at http://127.0.0.1:{PORT}")
    app.load_bundle()
    # Closing the Terminal window should also close the sign-in window
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: sys.exit())
    url = f"http://127.0.0.1:{PORT}"
    print(f"Playlist Importer is running at {url}\nKeep this window open. Press Ctrl+C to quit.")
    if "--no-browser" not in sys.argv:
        threading.Thread(target=lambda: (time.sleep(0.5), webbrowser.open(url)), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        app.save()
    finally:
        if app.window:
            app.window.close()


if __name__ == "__main__":
    main()
