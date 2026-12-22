"""CSV parsing, song matching and YouTube Music sign-in parsing. No web code here."""

import csv
import io
import re
import shlex
import unicodedata
from difflib import SequenceMatcher
from pathlib import PurePath

MAX_PLAYLIST = 5000  # YouTube's limit on songs in one playlist
GOOD_SCORE = 0.8

FIELDS = {
    "title": ["track name", "track title", "song name", "song title", "title", "track", "song", "name"],
    "artist": ["artist name s", "artist names", "artist name", "artists", "artist", "track artist", "performer"],
    "album": ["album name", "album title", "album", "release"],
    "playlist": ["playlist name", "playlist title", "playlist", "playlists", "folder"],
    "duration": ["duration ms", "track duration ms", "length ms", "duration", "track duration", "length", "time"],
    "video_id": ["video id", "videoid", "youtube id", "youtube video id", "youtube url", "youtube link"],
}


class ImportProblem(Exception):
    """A problem worth showing to the user as is."""


# ---------- CSV ----------

def _header_key(text):
    return re.sub(r"[\W_]+", " ", text.casefold()).strip()


def decode(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def read_rows(data):
    text = decode(data)
    first_line = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = max(",;\t|", key=first_line.count)
    rows = [r for r in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter) if any(c.strip() for c in r)]
    if not rows:
        raise ImportProblem("That file is empty.")
    return [c.strip() for c in rows[0]], rows[1:]


def detect_columns(header):
    keys = [_header_key(h) for h in header]
    found = {}
    for field, names in FIELDS.items():
        found[field] = next((header[keys.index(n)] for n in names if n in keys), None)
    return found


def parse_duration(value, column):
    """Seconds, from milliseconds, seconds or m:ss. None when unknown."""
    value = value.strip()
    if re.fullmatch(r"\d+(:\d{1,2}){1,2}", value):
        seconds = 0
        for part in value.split(":"):
            seconds = seconds * 60 + int(part)
        return seconds
    try:
        number = float(value)
    except ValueError:
        return None
    is_ms = "ms" in _header_key(column).split() or number > 10000
    return round(number / 1000 if is_ms else number) or None


def parse_video_id(value):
    value = value.strip()
    match = re.search(r"(?:[?&]v=|youtu\.be/|/shorts/)([\w-]{11})(?![\w-])", value)
    if match:
        return match.group(1)
    return value if re.fullmatch(r"[\w-]{11}", value) else None


def parse_files(files, mapping=None):
    """files: [(filename, bytes)]. mapping: {field: column name, or "" for none}.

    Returns (columns, mapping used, playlists, files without songs, rows skipped), playlists being
    [{"name", "tracks": [{"title", "artist", "album", "duration", "video_id"}]}].
    Rows for saved albums and artists, which TuneMyMusic includes, are skipped.
    """
    columns, used, playlists, no_songs, skipped = [], {}, {}, [], 0
    for filename, data in files:
        header, rows = read_rows(data)
        columns += [h for h in header if h and h not in columns]
        cols = detect_columns(header)
        for field, column in (mapping or {}).items():
            if field in cols and (not column or column in header):
                cols[field] = column or None
        for field, column in cols.items():
            used[field] = used.get(field) or column
        if not cols["title"] and not cols["video_id"]:
            no_songs.append(filename)
            continue
        index = {f: header.index(c) for f, c in cols.items() if c}

        keys = [_header_key(h) for h in header]
        type_index = keys.index("type") if "type" in keys else None

        for row in rows:
            if type_index is not None and type_index < len(row) and row[type_index].strip().lower() in ("album", "artist"):
                skipped += 1
                continue

            def cell(field):
                i = index.get(field)
                return row[i].strip() if i is not None and i < len(row) else ""

            video_id = parse_video_id(cell("video_id"))
            if not cell("title") and not video_id:
                continue
            name = cell("playlist") or PurePath(filename).stem.replace("_", " ").strip() or "Imported playlist"
            playlists.setdefault(name, []).append({
                "title": cell("title"),
                "artist": cell("artist"),
                "album": cell("album"),
                "duration": parse_duration(cell("duration"), cols["duration"] or ""),
                "video_id": video_id,
            })

    result = []
    for name, tracks in playlists.items():
        for start in range(0, len(tracks), MAX_PLAYLIST):
            part = f" ({start // MAX_PLAYLIST + 1})" if start else ""
            result.append({"name": clean_name(name, part), "tracks": tracks[start:start + MAX_PLAYLIST]})
    return columns, used, result, no_songs, skipped


def clean_name(name, suffix=""):
    """YouTube rejects < and > in playlist names, and names over 150 characters."""
    name = re.sub(r"[<>]", "", name).strip() or "Imported playlist"
    return name[:150 - len(suffix)] + suffix


# ---------- Matching ----------

NOISE = re.compile(
    r"\s*[\(\[](?:feat|ft|featuring|with)\b[^\)\]]*[\)\]]"
    r"|\s*[\(\[][^\)\]]*\b(?:remaster(?:ed)?|official|lyrics?|explicit)\b[^\)\]]*[\)\]]"
    r"|\s+-\s+[^-]*\bremaster(?:ed)?\b.*$"
    r"|\s+(?:feat|ft)\.?\s.*$",
    re.IGNORECASE,
)
VERSION_WORDS = {"live", "remix", "acoustic", "karaoke", "instrumental", "cover", "demo", "sped", "slowed", "tribute"}


# Shared labels like "(Radio Edit)" would make two different songs look alike
EDITION = re.compile(
    r"\s*(?:-\s+|[\(\[])(?:radio|single|album|original|extended)\s+(?:edit|version|mix)[\)\]]?\s*$", re.IGNORECASE)


def strip_noise(title):
    return NOISE.sub("", title).strip() or title


def core_title(title):
    title = strip_noise(title)
    return EDITION.sub("", title).strip() or title


MIX = r"\b(?:re)?mix(?:ed)?\b|\brmx\b|\bdub\b|\b(?:re)?edit\b|\brework\b|\bversion\b"
MIX_IN_BRACKETS = re.compile(rf"[\(\[]([^\(\)\[\]]*(?:{MIX})[^\(\)\[\]]*)[\)\]]", re.IGNORECASE)
MIX_AFTER_DASH = re.compile(rf"\s-\s(?!.*\s-\s)(.*(?:{MIX}).*)$", re.IGNORECASE)
PLAIN_MIX_WORDS = set("remix remixed mix mixed rmx dub edit reedit rework version original radio club extended album "
                      "single full length main the a s inch".split())


def mix_name(title):
    """Who or what a mix is named after: "Song - Bent Remix" gives "bent", "Song (Radio Edit)" gives ""."""
    title = strip_noise(title)
    match = MIX_IN_BRACKETS.search(title) or MIX_AFTER_DASH.search(title)
    words = normalise(match.group(1)).split() if match else []
    return " ".join(w for w in words if w not in PLAIN_MIX_WORDS and not w.isdigit())


def same_mix(a, b):
    mix_a, mix_b = mix_name(a), mix_name(b)
    if mix_a == mix_b or similarity(mix_a, mix_b) >= 0.6:
        return True
    # Some titles name the mix without brackets: "Serenity Now Fiord Remix"
    return any(mix and set(mix.split()) <= set(normalise(other).split()) for mix, other in ((mix_a, b), (mix_b, a)))


def normalise(text):
    text = unicodedata.normalize("NFKD", text.casefold()).replace("&", " and ")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"['’`]", "", text)
    return re.sub(r"[\W_]+", " ", text).strip()


def similarity(a, b):
    a, b = normalise(a), normalise(b)
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def split_artists(text):
    return [a.strip() for a in re.split(r"[,;/]|\s&\s|\s(?:feat|ft)\.?\s", text, flags=re.IGNORECASE) if a.strip()]


def score(track, candidate):
    """0 to 1: how sure we are that a search result is the song in the CSV."""
    title = similarity(core_title(track["title"]), core_title(candidate["title"]))
    # Video titles are often "Artist - Song"
    if track["artist"] and candidate["kind"] == "video" and " - " in candidate["title"]:
        title = max(title, similarity(core_title(track["title"]),
                                      core_title(candidate["title"].split(" - ", 1)[1])))
    if not track["artist"]:
        return round(title * 0.7, 3)  # a title alone is never certain

    wanted = [track["artist"], *split_artists(track["artist"])]
    offered = [candidate["artist"], *split_artists(candidate["artist"])]
    if candidate["kind"] == "video" and " - " in candidate["title"]:
        offered.append(candidate["title"].split(" - ", 1)[0])
    artist = max(similarity(w, o) for w in wanted for o in offered) if offered else 0

    total = title * 0.6 + artist * 0.4
    if title < 0.7 or artist < 0.6:
        total = min(total, 0.6)
    if not same_mix(track["title"], candidate["title"]):
        total = min(total, 0.7)
    ours = f'{track["title"]} {track["album"]}'
    theirs = f'{candidate["title"]} {candidate["album"]}'
    our_words, their_words = set(normalise(ours).split()), set(normalise(theirs).split())
    our_title, their_title = set(normalise(track["title"]).split()), set(normalise(candidate["title"]).split())
    for words in (our_words, their_words):
        if "mix" in words:
            words.add("remix")  # "Omni Trio Mix" and "Omni Trio Remix" are the same
    # A word in either title must turn up somewhere on the other side
    if VERSION_WORDS & ((our_title - their_words) | (their_title - our_words)):
        total -= 0.25
    if track["duration"] and candidate["duration"] and abs(track["duration"] - candidate["duration"]) > 20:
        total -= 0.15
    return round(max(total, 0), 3)


def _candidates(results, kind):
    out = []
    for r in results or []:
        if not r.get("videoId"):
            continue
        out.append({
            "video_id": r["videoId"],
            "title": r.get("title") or "",
            "artist": ", ".join(a["name"] for a in r.get("artists") or [] if a.get("name")),
            "album": (r.get("album") or {}).get("name") or "",
            "duration": r.get("duration_seconds"),
            "kind": kind,
        })
    return out


def find_song(yt, track):
    """Best candidates first, each with a "score"."""
    artists = split_artists(track["artist"])
    query = " ".join([strip_noise(track["title"]), *artists[:1]])
    found = {}
    for kind in ("song", "video"):
        for c in _candidates(yt.search(query, filter=kind + "s", limit=10)[:10], kind):
            c["score"] = score(track, c)
            found.setdefault(c["video_id"], c)
        if any(c["score"] >= GOOD_SCORE for c in found.values()):
            break
    # Prefer the right album between equally good results; sort is stable otherwise
    ranked = sorted(found.values(), key=lambda c: (-c["score"], -similarity(track["album"], c["album"])))
    return ranked[:6]


# ---------- Sign-in ----------

KEEP_HEADERS = ("cookie", "authorization", "x-goog-authuser", "x-goog-pageid", "x-goog-visitor-id")


def parse_signin(text):
    """Accepts "Copy as cURL (bash)" or copied request headers. Returns only the headers needed."""
    text = text.strip()
    headers = {}
    if text.startswith("curl "):
        if '^"' in text:
            raise ImportProblem('That is the Windows "cmd" version. Choose "Copy as cURL (bash)" instead.')
        try:
            args = shlex.split(text.replace("\\\r\n", " ").replace("\\\n", " ").replace(" $'", " '"))
        except ValueError:
            raise ImportProblem("The copied text looks cut off. Please copy it again.") from None
        for flag, value in zip(args, args[1:]):
            if flag in ("-H", "--header") and ":" in value:
                key, _, val = value.partition(":")
                headers[key.strip().lower()] = val.strip()
            elif flag in ("-b", "--cookie"):
                headers["cookie"] = value
    else:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for i, line in enumerate(lines):
            key, sep, value = line.partition(":")
            key = key.strip().lower()
            if key in KEEP_HEADERS and sep and value.strip():
                headers.setdefault(key, value.strip())
            elif key in KEEP_HEADERS and i + 1 < len(lines):  # Chrome puts the value on the next line
                headers.setdefault(key, lines[i + 1])

    headers = {k: v for k, v in headers.items() if k in KEEP_HEADERS}
    if "__Secure-3PAPISID" not in headers.get("cookie", "") or "SAPISIDHASH" not in headers.get("authorization", ""):
        raise ImportProblem(
            "That doesn't contain your sign-in. Make sure you're signed in to music.youtube.com, "
            'and copy a request whose name starts with "browse".'
        )
    headers.setdefault("x-goog-authuser", "0")
    headers["origin"] = "https://music.youtube.com"
    return headers
