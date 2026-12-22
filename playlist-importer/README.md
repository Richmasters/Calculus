# Playlist Importer

Copies the playlists in a CSV file to YouTube Music. It runs on your own computer.

## Start it

You need [Python 3.10 or newer](https://www.python.org/downloads/).

- **Windows:** double-click `start.bat`
- **Mac:** double-click `start.command` (if it's blocked, run `sh start.command` in Terminal)
- **Linux:** run `./start.command`

The app opens in your browser at http://127.0.0.1:8765.

## Use it

1. Choose your CSV file, or several at once.
2. Tick the playlists you want (try one first) and let it find the songs.
   Check the ones it wasn't sure about. Those are left out until you accept them.
3. Press the browser you use for YouTube Music to connect, then add the playlists.

You can pause or close the app at any point. Progress is saved in
`~/.playlist-importer`; your sign-in isn't saved, so you connect again next time.

## CSV files that work

One row per song, with a header row. Column names are detected, and you can
correct them on the page. Exports from Exportify, TuneMyMusic and Soundiiz follow
this layout. Without a playlist column, each file becomes one playlist named after the file.

```csv
Playlist name,Track name,Artist name,Album
Road Trip,Dreams,Fleetwood Mac,Rumours
```

## Good to know

- To connect, it reads your YouTube sign-in from the browser you pick, using
  [yt-dlp](https://github.com/yt-dlp/yt-dlp). On a Mac this asks for your login password.
- It uses [ytmusicapi](https://github.com/sigma67/ytmusicapi), an unofficial library, so a
  change at YouTube can break it. The official API's default daily quota would only cover about
  66 songs a day.
- New playlists are private. A song that appears twice in a playlist is added once.
- Songs you accept after an import are added to the end of the playlist.

## Tests

```bash
python -m unittest
```
