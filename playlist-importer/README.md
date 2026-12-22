# Playlist Importer

Copies the playlists in a CSV file to YouTube Music. It runs on your own computer.

## Start it

You need [Python 3.10 or newer](https://www.python.org/downloads/).

- **Windows:** double-click `start.bat`
- **Mac:** double-click `start.command` (if it's blocked, run `sh start.command` in Terminal)
- **Linux:** run `./start.command`

The app opens in your browser at http://127.0.0.1:8770.

## Use it

1. Choose your CSV file, or several at once.
2. Tick the playlists you want (try one first) and let it find the songs.
   Check the ones it wasn't sure about. Those are left out until you accept them.
3. Press **Sign in**, sign in to YouTube Music in the window that opens, then add the playlists.

You can pause or close the app at any point. Progress is saved in
`~/.playlist-importer`; your sign-in isn't saved, so you connect again next time.

## Chrome add-on

`extension/` adds already-matched playlists from inside music.youtube.com, using the sign-in the
page already has. It needs `extension/playlists.js` (not in the repo, as it's personal):

```js
window.PLAYLIST_IMPORTER_DATA = [["Playlist name", ["videoId1", "videoId2"]]]
```

Load it from `chrome://extensions` with Developer mode on, then **Load unpacked**.

## CSV files that work

One row per song, with a header row. Column names are detected, and you can
correct them on the page. Exports from Exportify, TuneMyMusic and Soundiiz follow
this layout. Without a playlist column, each file becomes one playlist named after the file.

```csv
Playlist name,Track name,Artist name,Album
Road Trip,Dreams,Fleetwood Mac,Rumours
```

## Good to know

- Signing in opens a separate Chrome (or Edge, Brave) window with a temporary profile, which is
  deleted when you quit. The app reads only that window's YouTube cookies.
- It uses [ytmusicapi](https://github.com/sigma67/ytmusicapi), an unofficial library, so a
  change at YouTube can break it. The official API's default daily quota would only cover about
  66 songs a day.
- New playlists are private. A song that appears twice in a playlist is added once.
- Songs you accept after an import are added to the end of the playlist.

## Tests

```bash
python -m unittest
```
