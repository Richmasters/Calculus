import json
import os
import tempfile
import threading
import time
from http.cookiejar import Cookie
from pathlib import Path
import unittest
from unittest import mock

os.environ["PLAYLIST_IMPORTER_HOME"] = tempfile.mkdtemp()
import app as web
import browser_signin
import importer
from importer import ImportProblem


def track(title, artist="", album="", duration=None):
    return {"title": title, "artist": artist, "album": album, "duration": duration, "video_id": None}


def hit(vid, title, artist, seconds=200, album=""):
    return {"videoId": vid.ljust(11, "x"), "title": title, "artists": [{"name": artist}],
            "album": {"name": album}, "duration_seconds": seconds}


class FakeYT:
    def __init__(self, songs=()):
        self.songs, self.created, self.added, self.fail_after = list(songs), [], {}, None

    def search(self, query, filter, limit):
        return self.songs if filter == "songs" else []

    def create_playlist(self, name, description, privacy):
        self.created.append((name, privacy))
        return f"PL{len(self.created)}"

    def add_playlist_items(self, pid, ids, duplicates):
        if self.fail_after == 0:
            return {"status": "STATUS_FAILED"}
        if self.fail_after:
            self.fail_after -= 1
        self.added.setdefault(pid, []).extend(ids)
        return {"status": "STATUS_SUCCEEDED"}


class CsvTests(unittest.TestCase):
    def parse(self, text, name="My_Mix.csv", mapping=None, encoding="utf-8"):
        return importer.parse_files([(name, text.encode(encoding))], mapping)

    def test_playlist_column_groups_songs(self):
        playlists = self.parse("Track name,Artist name,Album,Playlist name\nA,X,,One\nB,Y,,Two\nC,Z,,One\n")[2]
        self.assertEqual([(p["name"], len(p["tracks"])) for p in playlists], [("One", 2), ("Two", 1)])

    def test_exportify_layout_uses_file_name(self):
        p = self.parse('Track URI,Track Name,Album Name,Artist Name(s),Duration (ms)\nx,"Hi, You",Alb,"P;Q",215000\n')[2][0]
        self.assertEqual(p["name"], "My Mix")
        t = p["tracks"][0]
        self.assertEqual((t["title"], t["artist"], t["album"], t["duration"]), ("Hi, You", "P;Q", "Alb", 215))

    def test_encodings_and_delimiters(self):
        for encoding in ("utf-8-sig", "utf-16", "cp1252"):
            p = self.parse("Title;Artist\nDéjà Vu;Beyoncé\n", encoding=encoding)[2][0]
            self.assertEqual(p["tracks"][0]["artist"], "Beyoncé")

    def test_mapping_and_missing_song_column(self):
        text = "Foo,Bar\nDreams,Fleetwood Mac\n"
        self.assertEqual(self.parse(text)[3], ["My_Mix.csv"])
        t = self.parse(text, mapping={"title": "Foo", "artist": "Bar"})[2][0]["tracks"][0]
        self.assertEqual((t["title"], t["artist"]), ("Dreams", "Fleetwood Mac"))

    def test_saved_albums_and_artists_are_skipped(self):
        r = self.parse("Track name,Artist name,Playlist name,Type\nPuppy,Fluke,Favorite Albums,Album\n"
                       "Ren,,Favorite Artists,Artist\nAtom Bomb,Fluke,Good,Playlist\n")
        self.assertEqual(([p["name"] for p in r[2]], r[4]), (["Good"], 2))

    def test_oversized_playlist_is_split(self):
        self.assertEqual([len(p["tracks"]) for p in self.parse("Title\n" + "a\n" * 5001)[2]], [5000, 1])

    def test_video_ids(self):
        self.assertEqual(importer.parse_video_id("https://music.youtube.com/watch?v=dQw4w9WgXcQ&si=1"), "dQw4w9WgXcQ")
        self.assertIsNone(importer.parse_video_id("https://example.com"))


class MatchTests(unittest.TestCase):
    def best(self, t, *songs):
        return importer.find_song(FakeYT(songs), t)[0]

    def test_prefers_original_over_karaoke_and_live(self):
        b = self.best(track("Dreams - 2004 Remaster", "Fleetwood Mac"),
                      hit("k", "Dreams (Karaoke)", "Fleetwood Mac"), hit("l", "Dreams (Live)", "Fleetwood Mac"),
                      hit("ok", "Dreams", "Fleetwood Mac"))
        self.assertTrue(b["video_id"].startswith("ok"))
        self.assertGreaterEqual(b["score"], importer.GOOD_SCORE)

    def test_uncertain_cases_are_not_accepted(self):
        for t, song in [
            (track("Dreams", "Fleetwood Mac"), hit("a", "Dreams", "The Cranberries")),
            (track("Levels - Radio Edit", "Avicii"), hit("a", "Superlove (Radio Edit)", "Avicii")),
            (track("Born To Synthesize - Pole Folder Remix", "Mona Lisa Overdrive"),
             hit("a", "Born to Synthesize (Metafakt Remix)", "Mona Lisa Overdrive")),
            (track("Loaded", "Primal Scream"), hit("a", "Loaded (Andy Weatherall Mix)", "Primal Scream")),
            (track("Dreams"), hit("a", "Dreams", "Fleetwood Mac")),
            (track("Dreams - Live", "Fleetwood Mac"), hit("a", "Dreams", "Fleetwood Mac")),
        ]:
            self.assertLess(self.best(t, song)["score"], importer.GOOD_SCORE)

    def test_awkward_names(self):
        for title, artist, found_title, found_artist in [
            ("EARFQUAKE", "Tyler, The Creator", "EARFQUAKE", "Tyler, The Creator"),
            ("Magic - Original Mix", "Digicult", "Magic", "Digicult"),
            ("Mongoose - Tek Tonik Remix", "Art Of Trance", "Mongoose (Tektonik Remix)", "Art Of Trance"),
            ("Walking Wounded - Omni Trio Remix", "Everything But The Girl",
             "Walking Wounded (Omni Trio Mix)", "Everything But The Girl"),
            ("Serenity Now - Fiord Remix", "Ace Ventura", "Serenity Now Fiord Remix", "Ace Ventura"),
            ("Halo", "Beyoncé", "Halo", "Beyonce"),
            ("夜に駆ける", "YOASOBI", "夜に駆ける", "YOASOBI"),
            ("Stay (with Justin Bieber)", "The Kid LAROI;Justin Bieber", "STAY", "The Kid LAROI"),
            ("Live Forever", "Oasis", "Live Forever (Remastered)", "Oasis"),
        ]:
            self.assertGreaterEqual(self.best(track(title, artist), hit("a", found_title, found_artist))["score"],
                                    importer.GOOD_SCORE, title)


class SignInTests(unittest.TestCase):
    COOKIE = "a=1; __Secure-3PAPISID=abc/def"

    def test_formats(self):
        curl = (f"curl 'https://music.youtube.com/youtubei/v1/browse' \\\n  -H 'authorization: SAPISIDHASH 1_2' \\\n"
                f"  -b '{self.COOKIE}' \\\n  -H 'X-Goog-AuthUser: 1' \\\n  --data-raw '{{}}'")
        plain = f"POST /x HTTP/2\nHost: music.youtube.com\nCookie: {self.COOKIE}\nAuthorization: SAPISIDHASH 1_2\nX-Goog-AuthUser: 1"
        split = f"cookie\n{self.COOKIE}\nauthorization\nSAPISIDHASH 1_2\nx-goog-authuser\n1"
        for text in (curl, plain, split):
            headers = importer.parse_signin(text)
            self.assertEqual(headers["cookie"], self.COOKIE)
            self.assertEqual(headers["x-goog-authuser"], "1")
            headers["x-goog-visitor-id"] = "v"  # avoids a network call
            self.assertEqual(web.make_client(headers).auth_type.name, "BROWSER")

    def test_rejects_signed_out(self):
        with self.assertRaises(ImportProblem):
            importer.parse_signin("curl 'https://music.youtube.com' -H 'accept: */*'")


def cookie(domain, name, value="v"):
    return Cookie(0, name, value, None, False, domain, True, True, "/", True, True, None, False, None, None, {})


class BrowserSignInTests(unittest.TestCase):
    def test_only_youtube_cookies_are_kept(self):
        jar = [cookie(".youtube.com", "__Secure-3PAPISID"), cookie(".bank.com", "secret"), cookie(".google.com", "SID")]
        self.assertEqual(browser_signin.youtube_cookie(jar), "__Secure-3PAPISID=v")
        self.assertIsNone(browser_signin.youtube_cookie([cookie(".youtube.com", "PREF")]))

    def accounts(self, *names):
        def client(headers):
            fake = FakeYT()
            fake.get_account_info = lambda: {"accountName": names[int(headers["x-goog-authuser"])], "channelHandle": None}
            return fake
        app = web.App()
        with mock.patch.object(browser_signin, "signins", lambda b: ["c"]), mock.patch.object(web, "make_client", client):
            app.find_accounts("chrome")
        return app

    def test_choosing_an_account(self):
        app = self.accounts("Work", "Home")
        self.assertIsNone(app.client)
        app.use_account(1)
        self.assertEqual(app.account, "Home")
        self.assertTrue(app.client)
        self.assertEqual(self.accounts("Only").account, "Only")
        # YouTube may answer with the first account again for a number that doesn't exist
        self.assertEqual(self.accounts("Same", "Same").account, "Same")


class FakeWindow:
    def __init__(self, cookies, opened=True):
        self.cookies, self.opened, self.closed = list(cookies), opened, False

    def is_open(self):
        return self.opened

    def cookie(self):
        return self.cookies.pop(0) if len(self.cookies) > 1 else self.cookies[0]

    def close(self):
        self.closed = True


class WindowTests(unittest.TestCase):
    def sign_in(self, window):
        fake = FakeYT()
        fake.get_account_info = mock.Mock(side_effect=[ValueError, {"accountName": "Rich", "channelHandle": "@r"}])
        app = web.App()
        with mock.patch.object(web, "SignInWindow", lambda: window), mock.patch.object(web, "make_client", lambda h: fake), \
                mock.patch.object(web.time, "sleep", lambda s: None):
            app.open_window()
            for _ in range(200):
                if not app.signing_in:
                    break
                threading.Event().wait(0.01)
        return app

    def test_waits_until_signed_in(self):
        window = FakeWindow([None, "a", "b"])
        app = self.sign_in(window)
        self.assertEqual((app.account, app.error, window.closed), ("Rich @r", "", False))
        app.sign_out()
        self.assertTrue(window.closed)

    def test_closed_window_can_be_retried(self):
        app = self.sign_in(FakeWindow([None], opened=False))
        self.assertIn("closed", app.error)
        self.assertIsNone(app.window)


class JobTests(unittest.TestCase):
    def setUp(self):
        self.app = web.App()
        self.app.stop.wait = lambda seconds=None: False
        self.yt = FakeYT([hit("a", "Dreams", "Fleetwood Mac")])
        patcher = mock.patch.object(web, "make_client", lambda headers=None: self.yt)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app.client = self.yt

    def run_job(self, kind):
        self.app.start(kind)
        for _ in range(500):
            if not self.app.job:
                return
            time.sleep(0.01)
        self.fail("job did not finish")

    def test_match_then_import_leaves_out_uncertain(self):
        self.app.load([{"name": "One", "tracks": [track("Dreams", "Fleetwood Mac"), track("Dreams", "Someone"),
                                                  track("Dreams", "Fleetwood Mac")]}])
        self.run_job("match")
        self.assertEqual([t["status"] for t in self.app.playlists[0]["tracks"]], ["ready", "check", "ready"])
        self.run_job("import")
        self.assertEqual(self.yt.created, [("One", "PRIVATE")])
        self.assertEqual(self.yt.added["PL1"], ["axxxxxxxxxx"])
        self.assertIn("Someone", self.app.missing_csv())

    def test_bundle_fills_in_songs_and_keeps_created_playlists(self):
        song = {**track("Dreams", "Fleetwood Mac"), "status": "waiting", "candidates": []}
        found = {**song, "status": "ready", "video_id": "a" * 11}
        path = Path(tempfile.mkdtemp()) / "playlists.json"
        path.write_text(json.dumps([{"name": "One", "id": None, "selected": True, "tracks": [found]}]))
        with mock.patch.object(web, "BUNDLE", path):
            for old_id in (None, "PL9"):
                self.app.playlists = [{"name": "One", "id": old_id, "selected": False, "tracks": [dict(song)]}]
                self.app.load_bundle()
                p = self.app.playlists[0]
                self.assertEqual((p["id"], p["selected"], p["tracks"][0]["status"]), (old_id, True, "ready"))
            p["selected"] = False
            self.app.load_bundle()  # nothing left to fill in, so choices are left alone
            self.assertFalse(p["selected"])

    def test_only_ticked_playlists_are_searched(self):
        self.app.load([{"name": n, "tracks": [track("Dreams", "Fleetwood Mac")]} for n in ("One", "Two")])
        self.app.select(None, False)
        self.app.select(1, True)
        self.run_job("match")
        self.assertEqual([p["tracks"][0]["status"] for p in self.app.playlists], ["waiting", "ready"])

    def test_interrupted_import_resumes_after_restart(self):
        songs = [{**track(str(i)), "video_id": f"{i:011d}"} for i in range(120)]
        self.app.load([{"name": "Big", "tracks": songs}])
        self.yt.fail_after = 1
        self.run_job("import")
        self.assertTrue(self.app.error)
        self.app = web.App()  # reads saved progress
        self.app.stop.wait = lambda seconds=None: False
        self.app.client, self.yt.fail_after = self.yt, None
        self.run_job("import")
        self.assertEqual(len(self.yt.created), 1)
        self.assertEqual(self.yt.added["PL1"], [s["video_id"] for s in songs])


if __name__ == "__main__":
    unittest.main()
