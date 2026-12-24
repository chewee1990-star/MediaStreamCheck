# MediaStreamCheck

A local web app that scans your media folders — **Films & TV, Music, Audiobooks, and Comics** — checks what is available on streaming platforms, and sorts everything into plain-English decisions: **Safe to Delete**, **Rent or Buy Only**, **Keep Local**, or **Needs Review**. Run it locally in your browser; your files never leave your machine except for the provider lookups themselves.

## Quick start

Requires Python 3.11.

    py -3.11 RUN.py install   # install dependencies once
    py -3.11 RUN.py web       # start the app

Then open http://127.0.0.1:8766 (Windows users can double-click `RUN.bat` instead). Pick a library, choose a folder, and press Scan. All settings, caches, and your scan database live in the local `data\` folder — nothing is uploaded anywhere.

## Top 10 features

1. **Four library types, one scanner** — films/TV, music, audiobooks, and comics, each with tailored metadata extraction (tags, chapters, page counts) and provider checks.
2. **Streaming verdicts you can trust** — every item lands in exactly one bucket, and with "My Services" on, only your subscribed platforms count toward Safe to Delete. Unsubscribed availability never marks a file safe.
3. **Three-pane review workspace** — queues with counts and sizes, a grouped file list with bulk actions, and an inspector with ranked match candidates, confidence scores, and platform offers.
4. **Built-in media player** — listen/watch the actual file (audio, video, PDF comics) right in the review pane before deciding on it.
5. **Keyboard-first triage** — `↑`/`↓` navigate, `Enter` confirm, `J` reject, `K` skip, `L` lock Keep Local, `Ctrl+Z` undo, `Ctrl+K`/`Ctrl+F` search, `?` for the cheat sheet.
6. **Media Analyser dashboard** — file-size groups, codecs, resolutions, bitrates, containers, audio/subtitle languages, duration, and a quality score per file — each clickable to list matching files — plus two-axis scatter plots and optional ffprobe probing.
7. **Safe file handling** — Quarantine (reversible, with Undo) and permanent Delete, both behind dry-run confirmations showing exactly what will happen.
8. **Reports & exports** — an Availability Report with printable PDF, plus CSV/JSON/XLSX/M3U exports, selected-files export, and full scan-results export/import (library-aware, so restoring a backup lands you on the right library).
9. **Guided setup** — a step-by-step wizard that collects and live-tests API keys; keys can be exported/imported as JSON to move between machines or versions, or supplied via environment variables instead.
10. **Five themes & scheduling** — Dark, Light, Glass, Industrial, and Blueprint (plus System), daily scheduled scans with optional completion notifications, and results persisted in SQLite so rescans resume from cache.

Streaming checks use providers such as TMDb, Spotify, YouTube Music, Deezer, Apple Music, MusicBrainz, Audible/Kindle/Kobo, and JustWatch. Most work without any keys; the wizard explains the optional ones.

## Optional environment variables

| Variable | Purpose |
|---|---|
| `STREAMCHECK_PORT` | Web port (default `8766`) |
| `STREAMCHECK_HOST` | Bind address (default `127.0.0.1`) |
| `STREAMCHECK_TOKEN` | Require a login token |
| `STREAMCHECK_TMDB_API_KEY` | TMDb key (overrides UI/config) |
| `STREAMCHECK_SPOTIFY_ID` / `STREAMCHECK_SPOTIFY_SECRET` | Spotify app credentials |
| `STREAMCHECK_YOUTUBE_API_KEY` | YouTube Data API key |
| `STREAMCHECK_COMICVINE_KEY`, `STREAMCHECK_TRAKT_ID`, `STREAMCHECK_OMDB_KEY`, `STREAMCHECK_OPENSUBTITLES_KEY`, `STREAMCHECK_LASTFM_KEY` | Optional service keys |

## Current version: 4.1.0

New in 4.1:

- **Scan safety** — a scan stops before touching the library if a folder is not connected, or if it finds far fewer files than the library holds.
- **Play history** — Plex/Jellyfin play counts, plus Letterboxd, Trakt and Last.fm imports, feed "Most played" and the stale queues.
- **Cleanup utility** — identical-copy detection by content hash, hardlinking, leftovers, quarantine retention, Plex/Jellyfin-style renames, and verified archive moves. Everything previews first and can be undone.
- **Completeness & disk usage** — comic/franchise/discography gaps and a folder treemap.
- **Scheduling** — optional integrity check at the scheduled scan time.

Whenever the version changes, update `pyproject.toml`, `APP_VERSION` in `source\StreamCheckWeb.py`, the sidebar label in `source\templates\index.html`, and this README, and snapshot the project into a local `v<version>\` folder (excluding `.git\`, `data\`, caches and older snapshots).
