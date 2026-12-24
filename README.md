# StreamCheck â€” portable Python backup

This folder contains everything needed to run StreamCheck from Python, without
touching your main Python installation's settings directory.

## Contents

| Path | What it is |
|---|---|
| `RUN.bat` | Double-click launcher (Windows, interactive menu) |
| `RUN.py` | Cross-platform launcher (`web`, `tests`, `install`, `doctor`) |
| `requirements.txt` | Pinned Python 3.11 dependencies |
| `source\streamcheck_core.py` | Scanning/matching engine (extracted; no Tkinter code) |
| `source\StreamCheckWeb.py` | Flask + SSE web application (the supported UI) |
| `source\templates\index.html` | Page template |
| `source\static\app.js` / `app.css` | Frontend script and styles |
| `tests\test_streamcheck_web.py` | API test suite (44 tests) |

This folder is the single canonical copy of the project and is version
controlled with git (`data\` runtime files are git-ignored).
| `data\` | Created at runtime â€” config, cache and logs live here |

All settings, caches and error logs are redirected into `data\` by `RUN.py`, so
this backup is self-contained. Nothing is written to your normal `%APPDATA%`.

## Quick start (Windows)

Double-click **`RUN.bat`** and choose:

1. Web UI (browser â€” opens `http://127.0.0.1:8766`)
2. Run API tests
3. Install dependencies
4. Doctor / versions

## Command line

```powershell
cd "C:\Users\joshw\Downloads\StreamCheck-Backup"

py -3.11 RUN.py install    # install dependencies once
py -3.11 RUN.py web        # web UI, opens browser
py -3.11 RUN.py tests      # 44 API tests
py -3.11 RUN.py doctor     # check versions and paths
```

Use `py -3.11` explicitly: the default `py` may point to Python 3.15, which
does not have these packages installed.

## Optional environment variables

| Variable | Purpose | Default |
|---|---|---|
| `STREAMCHECK_PORT` | Web server port | `8766` |
| `STREAMCHECK_HOST` | Bind address | `127.0.0.1` |
| `STREAMCHECK_TOKEN` | Require a token (`/?token=...`) | none |
| `STREAMCHECK_TMDB_API_KEY` | TMDb key (overrides UI/config) | — |
| `STREAMCHECK_SPOTIFY_ID` / `STREAMCHECK_SPOTIFY_SECRET` | Spotify credentials | — |
| `STREAMCHECK_YOUTUBE_API_KEY` | YouTube Data API key | — |
| `STREAMCHECK_COMICVINE_KEY` | ComicVine key | — |
| `STREAMCHECK_TRAKT_ID`, `STREAMCHECK_OMDB_KEY`, `STREAMCHECK_OPENSUBTITLES_KEY` | Optional service keys | — |

Secrets set via environment variables override the UI/config values and are
never sent to the browser. Use the **🧙 Setup wizard** button (Source card)
for guided, tested credential entry instead.

Example LAN use:

```powershell
$env:STREAMCHECK_HOST="0.0.0.0"
$env:STREAMCHECK_TOKEN="mysecret"
py -3.11 RUN.py web
```

Then open `http://<your-ip>:8766/?token=mysecret`.

## Dependencies

Required: Flask, Werkzeug, requests, waitress, RapidFuzz, openpyxl, Pillow, mutagen.
Optional: ytmusicapi (confirmed YouTube Music search), pypdf (PDF comic metadata).
The web app degrades gracefully if the optional packages are missing.
(Desktop-only packages such as plyer/tkinterdnd2 are no longer needed.)

Alternatively install as a package: `py -3.11 -m pip install .` provides the
`streamcheck-web` console command (see `pyproject.toml`). CI
(`.github/workflows/ci.yml`) runs compile + the test suite on every push.

## Web UI features

- Typed SSE events (state/progress/log/done, no polling), pause/resume,
  rotating per-file error log (`errors.log`, 1 MB × 3)
- Scheduled daily scans (Scanning card; next run shown in the status bar),
  optional browser notification when a scan finishes, Undo for Clear/Confirm
- Token login (`POST /api/login`, HttpOnly cookie + CSRF header) when
  `STREAMCHECK_TOKEN` is set; artwork images served via a caching proxy
  (`/api/artwork`); database backup download from the Health dialog
- Folder browser (all drives + network shares), Plex/Jellyfin servers
- Settings view (⚙ button), setup wizard for credentials, dark/light/system themes
- URL reflects library/filters/view/page; paginated results (50/100/200 per page)
- Table and poster/artwork grid, bulk confirm for low-confidence matches
- Storage in SQLite (`streamcheck.db`): legacy JSON caches import automatically
  on first run; completed scan rows persist per file, so scans are resumable
- Matching sources: TMDb, TVmaze, TheTVDB, Trakt, AniDB, OMDb, AniDB,
  OpenSubtitles hash, local IMDb dataset, NFO/MKV tags, Plex/Jellyfin GUIDs

### Library types (web UI, Library selector in the sidebar)

- **Films & TV** â€” TMDb availability, Shows with missing-episode checks
- **Music** â€” MP3/FLAC/OGG/M4A/â€¦ tracks (tags via mutagen, ffprobe and filename
  fallbacks) checked against Spotify (needs Client ID/Secret), YouTube Music
  (ytmusicapi, YouTube API key, or a search link), Deezer, Apple Music/iTunes
  and MusicBrainz (ISRC-aware). Albums view with missing-track checks, 30-second
  previews where the provider supplies them.
- **Audiobooks** â€” one row per book (chapters in a folder are grouped, missing
  chapter numbers flagged). Checks Audible, Spotify audiobooks, Apple Books,
  Kindle/Amazon product pages (via ISBN from Google Books/Open Library) and Kobo.
  Audible/Kindle entries without an ASIN/ISBN are clearly-marked search links.
- **Comics** â€” CBZ (ComicInfo.xml), CBR, CB7/CBT, PDF and EPUB. Checks
  Kindle/comiXology, Google Play Books, Kobo and (optionally) ComicVine.
  Series grouping by title/publisher.

Each library type has its own cache (`data\MediaStreamChecker\web\*_cache.json`),
health dashboard, duplicates detection and CSV/JSON/XLSX export. StreamCheck
is web-only; there is no desktop executable.

All four library types share one scan pipeline and one provider-plugin
registry (`run_providers` in `StreamCheckWeb.py`): each service (Spotify,
Deezer, Audible, Kindle, ComicVine, …) is a registered plugin, and the
frontend renders every library from one config-driven view definition.

- Shows/Albums/Series grouping,
  Library health dashboard (incl. confidence histogram)
- CSV / JSON / XLSX / M3U playlist export

Run `py -3.11 RUN.py tests` after any change to confirm the API still works.

v3 additions: Media Analyser (rail → Media Analyser) with facet counts for
container, codecs, resolution, file-size groups, duration, bitrate, quality
grade/score, audio/subtitle languages — click any value to list its files,
and plot any two metrics (duration, size, bitrate, quality, year) with
click-to-open points; ffprobe probing fills in stream languages/bitrates and
caches them per file. Themes: Dark, Light, Glass, Industrial, Blueprint,
System (top-bar ☾ button cycles). API keys can be exported/imported as JSON
(Settings → API keys) to carry them between versions/machines. Availability
"Open" links go to the chosen platform's own search, with a JustWatch row
for cross-checking.

v4.1 additions:

- **Scan safety:** a scan stops before touching the library when a folder is not
  connected, or when it finds far fewer files than the library holds (under 80%).
  The previous library is kept; tick the confirmation to accept a smaller library.
- **Play history:** Plex and Jellyfin play counts and last-played dates (movies,
  episodes and music) feed "Most played" and the stale queues. Import Letterboxd
  (`watched.csv`), Trakt history (JSON) or Last.fm (API key and username) in Settings.
  Imports only ever raise play counts, and each source is replaced on re-import.
- **Cleanup utility:** identical-copy detection by content hash (size, partial hash,
  then SHA-256), hardlinking extra copies (same volume, undoable), leftovers (partial
  downloads, subtitles with no video, junk files, empty folders), quarantine retention
  with a dry-run purge, Films & TV renames to Plex/Jellyfin naming (undoable, carries
  decisions with the file), archive-and-verify moves (undoable), and cover-art saving.
  Artist name variants and compilation candidates are report-only.
- **Completeness utility:** comic issue gaps, TMDb franchise gaps, and MusicBrainz
  discography gaps for an artist.
- **Disk usage:** folder treemap with a sortable table for the current library.
- **Progress:** "Reviewed X of Y" for each library in Step 2.
- **Scheduling:** optional integrity check at the scheduled scan time.

## Versioning

Current version: **4.1.0**. Whenever changes are made, increment the version
minor (features) or patch (fixes), updating both `pyproject.toml` and the
sidebar version label in `source\templates\index.html`. When the version
increments, also create a snapshot subfolder in the project root named
`v<version>\` (e.g. `v2.1\`, `v2.1.1\`) containing a copy of the updated project
(excluding `.git\`, `data\`, caches and previous `v*` snapshots). Snapshot
folders are local copies and are git-ignored.







