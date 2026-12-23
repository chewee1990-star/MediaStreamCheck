"""Automated API tests for StreamCheckWeb. Run: py -3.11 test_streamcheck_web.py"""
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

BASE = tempfile.mkdtemp(prefix="scweb_test_")
os.environ["APPDATA"] = BASE
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for candidate in (os.path.join(ROOT, "source"), r"C:\Users\joshw\Downloads"):
    if os.path.exists(os.path.join(candidate, "streamcheck_core.py")):
        sys.path.insert(0, candidate)
        break

import streamcheck_core as core  # noqa: E402
core.CONFIG_PATH = os.path.join(BASE, "config.json")
core.CACHE_PATH = os.path.join(BASE, "scan_cache.json")

import StreamCheckWeb as web  # noqa: E402


class WebApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = web.app.test_client()

    def test_01_index(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"StreamCheck", r.data)

    def test_02_config_defaults(self):
        r = self.client.get("/api/config")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(data["source"], "Folder")
        self.assertTrue(data["use_tvmaze"])

    def test_03_config_persist(self):
        current = self.client.get("/api/config").get_json()
        current["region"] = "US"
        r = self.client.post("/api/config", json=current)
        self.assertEqual(r.status_code, 200)
        with open(core.CONFIG_PATH, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["region"], "US")
        current["currency"] = "£"
        self.client.post("/api/config", json=current)

    def test_04_status(self):
        r = self.client.get("/api/status")
        data = r.get_json()
        for key in ("scanning", "paused", "current", "total", "errors", "services"):
            self.assertIn(key, data)

    def test_05_browse(self):
        r = self.client.get("/api/browse?path=" + BASE.replace("\\", "%5C"))
        self.assertEqual(r.status_code, 200)
        self.assertIn("entries", r.get_json())

    def test_06_results_and_analysis(self):
        for path in ("/api/results", "/api/shows", "/api/health"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)

    def test_07_exports(self):
        for fmt, mime in (
            ("csv", "text/csv"), ("json", "application/json"),
            ("xlsx", "spreadsheetml"),
        ):
            r = self.client.get("/api/export?fmt=" + fmt)
            self.assertEqual(r.status_code, 200, fmt)
            self.assertIn(mime, r.content_type, fmt)

    def test_08_pause_resume_stop(self):
        for path in ("/api/pause", "/api/resume", "/api/stop", "/api/clear"):
            r = self.client.post(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertTrue(r.get_json()["ok"])

    def test_09_sse(self):
        r = self.client.get("/api/events", buffered=False)
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/event-stream", r.content_type)

    def test_10_matching_helpers(self):
        self.assertEqual(web.normalise_title("The.Show.Name.S01E02"), "show name s01e02")
        a = web.match_score("Show Name", {"title": "Name, Show"})
        self.assertGreater(a, 70)
        self.assertLessEqual(a, 100)
        self.assertEqual(web.match_score("Alpha", {"title": "Beta"}) < 40, True)

    def test_11_favicon(self):
        self.assertEqual(self.client.get("/favicon.ico").status_code, 204)

    def test_12_diagnostics(self):
        r = self.client.get("/api/errors")
        self.assertEqual(r.status_code, 200)
        self.assertIn("lines", r.get_json())
        r = self.client.get("/api/imdb/status")
        self.assertEqual(r.status_code, 200)
        self.assertIn("installed", r.get_json())

    def test_13_rate_limiter(self):
        old = web.TMDB_LIMITER.rate
        web.TMDB_LIMITER.configure(120)
        self.assertEqual(web.TMDB_LIMITER.rate, 120)
        web.TMDB_LIMITER.configure(old)

    def test_14_opensubtitles_hash(self):
        p = os.path.join(BASE, "hash.bin")
        with open(p, "wb") as fh:
            fh.write(b"x" * 70000)
        h = web.opensubtitles_hash(p)
        self.assertEqual(len(h), 16)
        self.assertTrue(all(c in "0123456789abcdef" for c in h))

    def test_15_explanation_payload(self):
        # Mock every network path so the suite stays fast and offline.
        old_candidates = web.ORIGINAL_SEARCH_CANDIDATES
        web.ORIGINAL_SEARCH_CANDIDATES = lambda *a, **k: [
            {"id": 1, "title": "Nonexistent Film ZZZ", "year": "2020"}]
        web.CURRENT_CFG["cfg"] = {"use_tvmaze": False, "review_threshold": 70}
        try:
            result = web.enhanced_search("x", "Nonexistent Film ZZZ", "movie", year="2020")
            self.assertIsNotNone(result)
            self.assertIn("explanation", result)
            self.assertEqual(result["explanation"]["source_won"], "tmdb")
        finally:
            web.ORIGINAL_SEARCH_CANDIDATES = old_candidates
            web.CURRENT_CFG["cfg"] = {}

    def test_17_drives(self):
        r = self.client.get("/api/browse")
        data = r.get_json()
        self.assertIn("drives", data)
        self.assertTrue(any(d["path"].startswith(("C:", "/")) for d in data["drives"]))

    def test_16_episode_endpoint(self):
        class FakeResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return [{"season": 1, "number": 2, "name": "Ep", "airdate": "2020-01-01"}]

        old_tv, old_req = web.tvmaze_lookup, web.engine._request_with_retry
        web.tvmaze_lookup = lambda t: {"id": 1, "title": t}
        web.engine._request_with_retry = lambda *a, **k: FakeResponse()
        try:
            r = self.client.get("/api/shows/episodes?title=Show&season=1")
            data = r.get_json()
            self.assertEqual(r.status_code, 200)
            self.assertEqual(len(data["episodes"]), 1)
            self.assertEqual(data["source"], "TVmaze")
        finally:
            web.tvmaze_lookup, web.engine._request_with_retry = old_tv, old_req

    def test_18_music_filename_parsing(self):
        from streamcheck_metadata import parse_music_filename
        parsed = parse_music_filename("01 - Daft Punk - One More Time.mp3")
        self.assertEqual(parsed["track_no"], 1)
        self.assertEqual(parsed["artist"], "Daft Punk")
        self.assertEqual(parsed["title"], "One More Time")
        parsed = parse_music_filename("Some Artist - Some Song.flac")
        self.assertEqual(parsed["artist"], "Some Artist")

    def test_19_music_scoring_and_providers(self):
        local = {"title": "One More Time", "artist": "Daft Punk", "album": "Discovery",
                 "year": 2001, "duration_sec": 320, "isrc": "GBDUW0000053"}
        cand = {"title": "One More Time", "artist": "Daft Punk", "album": "Discovery",
                "year": 2001, "duration_sec": 320, "isrc": "GBDUW0000053"}
        self.assertEqual(web.score_track_candidate(local, cand), 100)
        parsed = web.parse_deezer_tracks({"data": [{
            "id": 1, "title": "One More Time", "artist": {"name": "Daft Punk"},
            "album": {"title": "Discovery", "cover_xl": "https://img/x.jpg"},
            "duration": 320, "link": "https://deezer.example/1", "preview": "",
            "isrc": "GBDUW0000053"}]})
        self.assertEqual(parsed[0]["isrc"], "GBDUW0000053")
        parsed = web.parse_itunes_songs({"results": [{
            "trackName": "One More Time", "artistName": "Daft Punk",
            "collectionName": "Discovery", "trackTimeMillis": 320000,
            "trackViewUrl": "https://music.apple.example/1",
            "artworkUrl100": "https://img.example/100x100bb.jpg", "previewUrl": ""}]})
        self.assertIn("600x600bb.jpg", parsed[0]["artwork_url"])

    def test_20_music_scan_mocked(self):
        folder = os.path.join(BASE, "music"); os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "Daft Punk - One More Time.mp3")
        with open(path, "wb") as fh:
            fh.write(b"fake audio" * 50)
        old = (web.deezer_track_search, web.itunes_track_search,
               web.musicbrainz_track_search)
        web.deezer_track_search = lambda l: [{
            "title": "One More Time", "artist": "Daft Punk", "album": "Discovery",
            "duration_sec": 320, "year": 2001, "url": "https://deezer.example/1",
            "external_id": "1", "artwork_url": "", "preview_url": "",
            "isrc": "GBDUW0000053"}]
        web.itunes_track_search = lambda l, cfg: []
        web.musicbrainz_track_search = lambda l: []
        try:
            web.scan_library_worker("music", {
                "library_kind": "music", "folder": folder, "region": "GB",
                "workers": 1, "exclude_keywords": "", "use_spotify": False,
                "use_deezer": True, "use_apple_music": False,
                "use_musicbrainz": False, "use_youtube_music": True,
                "youtube_api_key": ""})
        finally:
            (web.deezer_track_search, web.itunes_track_search,
             web.musicbrainz_track_search) = old
        self.assertEqual(len(web.MUSIC_ROWS), 1)
        row = web.MUSIC_ROWS[0]
        self.assertEqual(row["type"], "Music")
        self.assertIn("Deezer", row["provider_names"])
        yt = [p for p in row["music_providers"] if p["name"] == "YouTube Music"][0]
        # With ytmusicapi installed this is a confirmed "found"; otherwise a
        # search-link fallback. Accept whichever the environment provides.
        self.assertEqual(
            yt["status"], "found" if web.HAVE_YTMUSICAPI else "search_link")
        r = self.client.get("/api/results?library=music")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()), 1)
        r = self.client.get("/api/health?library=music")
        self.assertEqual(r.get_json()["kind"], "music")

    def test_21_audiobook_grouping(self):
        root = os.path.join(BASE, "audiobooks")
        book_dir = os.path.join(root, "Jane Author", "The Great Book")
        os.makedirs(book_dir, exist_ok=True)
        metas = []
        for number, name in [(1, "01 - Prelude.mp3"), (3, "03 - Climax.mp3")]:
            path = os.path.join(book_dir, name)
            with open(path, "wb") as fh:
                fh.write(b"audio" * 20)
            metas.append({"filepath": path, "title": name, "artist": "Jane Author",
                          "author": "Jane Author", "album": "The Great Book",
                          "year": 2020, "track_no": number, "disc_no": 0,
                          "duration_sec": 600, "file_size": 100,
                          "audio_format": "MP3", "isbn": "", "asin": "",
                          "series": "", "series_index": "", "narrator": ""})
        books = web.group_audiobooks(metas, root)
        self.assertEqual(len(books), 1)
        self.assertEqual(books[0]["chapters"], 2)
        self.assertEqual(books[0]["duration_sec"], 1200)
        self.assertEqual(web.chapter_gaps(books[0]), [2])
        self.assertEqual(web.isbn10_from_isbn13("9781234567890"), "123456789X")
        url = web.amazon_product_url("9781234567890", "GB")
        self.assertIn("amazon.co.uk/dp/123456789X", url)

    def test_22_comic_metadata(self):
        import zipfile
        folder = os.path.join(BASE, "comics"); os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "Saga #001 (2012).cbz")
        xml = ("<ComicInfo><Series>Saga</Series><Number>1</Number>"
               "<Writer>Brian K. Vaughan</Writer><Publisher>Image Comics</Publisher>"
               "<Year>2012</Year><PageCount>22</PageCount></ComicInfo>")
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("ComicInfo.xml", xml)
            for i in range(3):
                archive.writestr(f"p{i}.jpg", b"img")
        meta = web.read_comic_metadata(path)
        self.assertEqual(meta["series"], "Saga")
        self.assertEqual(meta["writer"], "Brian K. Vaughan")
        self.assertEqual(meta["page_count"], 22)
        parsed = web.parse_comic_filename("Saga #001 (2012).cbz")
        self.assertEqual(parsed["series"], "Saga")
        self.assertEqual(parsed["number"], "001")

    def test_23_library_endpoints(self):
        for path in ("/api/results?library=music", "/api/results?library=comic",
                     "/api/results?library=audiobook", "/api/shows?library=music",
                     "/api/shows?library=comic", "/api/health?library=comic",
                     "/api/albums/tracks", "/api/audiobooks/chapters"):
            r = self.client.get(path)
            self.assertIn(r.status_code, (200, 400, 404), path)
        r = self.client.get("/api/export?fmt=csv&library=music")
        self.assertEqual(r.status_code, 200)
        self.assertIn("artist", r.get_data(as_text=True))
        r = self.client.get("/api/export?fmt=json&library=comic")
        self.assertEqual(r.status_code, 200)

    def test_25_concurrent_lookup_cache(self):
        # Regression: parallel workers writing deezer/musicbrainz.json used to
        # fail with WinError 5/32 and lose entries (shared .tmp + no lock).
        import threading
        errors = []

        def worker(n):
            for i in range(15):
                try:
                    web.lookup_cache_set("deezer", f"k-{n}-{i}", {"v": i})
                    web.lookup_cache("deezer", f"k-{n}-{i}")
                except Exception as exc:  # noqa: BLE001
                    errors.append(str(exc))

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        # All 90 entries survive in the DB (no lost updates), not just memory:
        web._LOOKUP_MEM.get("deezer", {}).clear()
        for n in range(6):
            for i in range(15):
                self.assertEqual(
                    web.lookup_cache("deezer", f"k-{n}-{i}"), {"v": i})

    def test_26_frontend_assets(self):
        for path, needle in (("/static/app.js", b"loadResults"),
                             ("/static/app.css", b"--primary")):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertIn(needle, r.data)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("/static/app.css", page)
        self.assertIn("/static/app.js", page)
        self.assertNotIn("<style>", page)

    def test_24_config_music_defaults(self):
        data = self.client.get("/api/config").get_json()
        for key in ("library_kind", "spotify_client_id", "use_youtube_music",
                    "check_audible", "check_kindle_comics", "comicvine_key"):
            self.assertIn(key, data)

    def test_27_provider_registry(self):
        kinds = {}
        for plugin in web.get_providers():
            for kind in plugin.kinds:
                kinds.setdefault(kind, set()).add(plugin.name)
        self.assertIn("Spotify", kinds["music"])
        self.assertIn("YouTube Music", kinds["music"])
        self.assertIn("Audible", kinds["audiobook"])
        self.assertIn("Kindle / comiXology", kinds["comic"])
        item = web.Item("music", "k", "p.mp3", {
            "title": "One More Time", "artist": "Daft Punk", "album": "Discovery",
            "year": 2001, "duration_sec": 320, "isrc": ""})
        self.assertEqual(item.kind, "music")
        self.assertEqual(item["title"], "One More Time")
        old = (web.deezer_track_search, web.itunes_track_search)
        web.deezer_track_search = lambda l: (_ for _ in ()).throw(RuntimeError("boom"))
        web.itunes_track_search = lambda l, cfg: [{
            "title": "One More Time", "artist": "Daft Punk", "album": "Discovery",
            "duration_sec": 320, "year": 2001, "url": "https://apple.example/1",
            "external_id": "9", "artwork_url": "", "preview_url": ""}]
        try:
            result = web.run_providers("music", item, {
                "use_spotify": False, "use_youtube_music": False,
                "use_deezer": True, "use_apple_music": True,
                "use_musicbrainz": False})
        finally:
            web.deezer_track_search, web.itunes_track_search = old
        names = [h["name"] for h in result["hits"]]
        self.assertIn("Apple Music", names)
        self.assertTrue(any("boom" in n for n in result["notes"]))

    def test_28_grouped_video_and_adapters(self):
        old_rows = web.engine.all_results
        web.engine.all_results = [
            {"filepath": r"C:\v\Show.S01E01.mkv", "title": "Show",
             "matched": "Show (2020)", "type": "TV", "season": 1, "episodes": [1],
             "streaming_names": ["Netflix"], "on_streaming": True,
             "tmdb_id": 7, "year": "2020"},
            {"filepath": r"C:\v\Show.S01E03.mkv", "title": "Show",
             "matched": "Show (2020)", "type": "TV", "season": 1, "episodes": [3],
             "streaming_names": ["Netflix"], "on_streaming": True,
             "tmdb_id": 7, "year": "2020"},
        ]
        try:
            groups = web.grouped_data("video")
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0]["owned"], ["S01E01", "S01E03"])
            self.assertEqual(groups[0]["episodes"], 2)
            r = self.client.get("/api/shows?library=video")
            self.assertEqual(r.status_code, 200)
        finally:
            web.engine.all_results = old_rows
        for kind in web.LIBRARY_KINDS:
            adapter = web.get_adapter(kind)
            self.assertEqual(adapter.kind, kind)
            self.assertTrue(callable(adapter.process))
            self.assertTrue(callable(adapter.collect))

    def test_29_isrc_short_circuit(self):
        calls = {"itunes": 0}
        old = (web.deezer_track_search, web.itunes_track_search)
        web.deezer_track_search = lambda l: [{
            "title": "One More Time", "artist": "Daft Punk", "album": "Discovery",
            "duration_sec": 320, "year": 2001, "url": "https://deezer.example/1",
            "external_id": "1", "artwork_url": "", "preview_url": "",
            "isrc": "GBDUW0000053"}]

        def fake_itunes(l, cfg):
            calls["itunes"] += 1
            return []

        web.itunes_track_search = fake_itunes
        item = {"title": "One More Time", "artist": "Daft Punk",
                "duration_sec": 320, "isrc": "GBDUW0000053"}
        cfg = {"use_spotify": False, "use_youtube_music": False,
               "use_deezer": True, "use_apple_music": True,
               "use_musicbrainz": False, "short_circuit_isrc": True}
        try:
            result = web.run_providers("music", item, cfg)
            self.assertEqual(calls["itunes"], 0)
            self.assertIn("Deezer", [h["name"] for h in result["hits"]])
            self.assertTrue(any("ISRC" in n for n in result["notes"]))
            web.run_providers("music", item, dict(cfg, short_circuit_isrc=False))
            self.assertEqual(calls["itunes"], 1)
        finally:
            web.deezer_track_search, web.itunes_track_search = old

    def test_30_pagination(self):
        old_rows = web.engine.all_results
        web.engine.all_results = [
            {"filepath": f"C:\\v\\{i}.mkv", "title": f"T{i}", "matched": f"T{i}",
             "type": "Film", "providers": "", "provider_names": [],
             "streaming_names": [], "on_streaming": False}
            for i in range(5)]
        try:
            data = self.client.get(
                "/api/results?library=video&limit=2&offset=2").get_json()
            self.assertEqual(data["total"], 5)
            self.assertEqual([r["title"] for r in data["rows"]], ["T2", "T3"])
            data = self.client.get(
                "/api/results?library=video&limit=-1&offset=4").get_json()
            self.assertEqual(len(data["rows"]), 1)
            self.assertEqual(
                self.client.get("/api/results?limit=abc").status_code, 400)
        finally:
            web.engine.all_results = old_rows

    def test_31_audiobook_cache_first(self):
        folder = os.path.join(BASE, "ab_cache", "Author", "Book")
        os.makedirs(folder, exist_ok=True)
        for name in ("01 - A.mp3", "02 - B.mp3"):
            with open(os.path.join(folder, name), "wb") as fh:
                fh.write(b"audio" * 20)
        old_gb, old_ol = web.google_books_search, web.open_library_search
        web.google_books_search = lambda *a, **k: []
        web.open_library_search = lambda *a, **k: []
        cfg = {"library_kind": "audiobook",
               "folder": os.path.dirname(os.path.dirname(folder)),
               "region": "GB", "workers": 1, "exclude_keywords": "",
               "check_apple_books": False, "check_spotify_audiobooks": False}
        try:
            web.scan_library_worker("audiobook", cfg)
            self.assertEqual(len(web.AUDIOBOOK_ROWS), 1)
            self.assertGreaterEqual(web.DB.count_items("audiobook"), 1)
            reads = []
            old_read = web.read_audio_metadata

            def counting(path):
                reads.append(path)
                return old_read(path)

            web.read_audio_metadata = counting
            try:
                web.scan_library_worker("audiobook", cfg)
            finally:
                web.read_audio_metadata = old_read
            self.assertEqual(len(web.AUDIOBOOK_ROWS), 1)
            self.assertEqual(reads, [])
        finally:
            web.google_books_search, web.open_library_search = old_gb, old_ol

    def test_32_env_secrets(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {
                "STREAMCHECK_SPOTIFY_SECRET": "env-secret-xyz",
                "STREAMCHECK_TMDB_API_KEY": "env-tmdb"}):
            data = self.client.get("/api/config").get_json()
            self.assertTrue(data["env_secrets"]["spotify_client_secret"])
            self.assertEqual(data["spotify_client_secret"], "")
            self.assertEqual(data["api_key"], "")
            effective = web.apply_env_secrets({})
            self.assertEqual(effective["spotify_client_secret"], "env-secret-xyz")
            # POST must not overwrite env-backed keys on disk
            self.client.post("/api/config", json={
                "spotify_client_secret": "posted-value", "currency": "£"})
            with open(core.CONFIG_PATH, encoding="utf-8") as fh:
                self.assertNotEqual(
                    json.load(fh).get("spotify_client_secret"), "posted-value")

    def test_33_credential_endpoints(self):
        class FakeResponse:
            def __init__(self, status_code):
                self.status_code = status_code

        old_get = web.requests.get
        web.requests.get = lambda url, params=None, timeout=None: FakeResponse(
            200 if params["api_key"] == "good-key" else 401)
        try:
            r = self.client.post("/api/credentials/test/tmdb",
                                 json={"api_key": "bad"})
            self.assertFalse(r.get_json()["ok"])
            r = self.client.post("/api/credentials/test/tmdb",
                                 json={"api_key": "good-key"})
            self.assertTrue(r.get_json()["ok"])
            r = self.client.post("/api/credentials/test/spotify", json={})
            self.assertFalse(r.get_json()["ok"])
            r = self.client.post("/api/credentials/test/youtube", json={})
            self.assertIn("ok", r.get_json())
        finally:
            web.requests.get = old_get

    def test_34_typed_sse_and_logging(self):
        from logging.handlers import RotatingFileHandler
        self.assertTrue(any(isinstance(h, RotatingFileHandler)
                            for h in web.logger.handlers))
        r = self.client.get("/api/events", buffered=False)
        first = next(r.response)
        self.assertTrue(first.startswith(b"event: state"), first[:60])
        r.close()
        before = ""
        if os.path.exists(web.LOG_PATH):
            before = open(web.LOG_PATH, encoding="utf-8").read()
        web.add_error("phase4 logger test")
        after = open(web.LOG_PATH, encoding="utf-8").read()
        self.assertIn("phase4 logger test", after[len(before):])

    def test_35_transient_failure_not_cached(self):
        web._LOOKUP_MEM.get("deezer", {}).pop("daft punk|one more time", None)
        calls = {"n": 0}
        old_http = web.http_json

        def fake_http(*a, **k):
            calls["n"] += 1
            return None

        web.http_json = fake_http
        try:
            item = {"artist": "Daft Punk", "title": "One More Time"}
            self.assertEqual(web.deezer_track_search(item), [])
            self.assertEqual(web.deezer_track_search(item), [])
            self.assertEqual(calls["n"], 2)  # retried, not served from cache
            self.assertIsNone(web.DB.lookup_get("deezer", "daft punk|one more time"))
        finally:
            web.http_json = old_http

    def test_36_server_sort_with_pagination(self):
        old_rows = web.engine.all_results
        web.engine.all_results = [
            {"filepath": f"C:\\v\\{t}.mkv", "title": t, "matched": t,
             "type": "Film", "providers": "", "provider_names": [],
             "streaming_names": [], "on_streaming": False}
            for t in ("Charlie", "Alpha", "Bravo")]
        try:
            data = self.client.get(
                "/api/results?library=video&sort=matched&dir=1&limit=2").get_json()
            self.assertEqual([r["title"] for r in data["rows"]], ["Alpha", "Bravo"])
            self.assertEqual(data["total"], 3)
            data = self.client.get(
                "/api/results?library=video&sort=matched&dir=-1").get_json()
            self.assertEqual(data[0]["title"], "Charlie")
            r = self.client.get("/api/results?library=video&sort=bogus")
            self.assertEqual(r.status_code, 200)
        finally:
            web.engine.all_results = old_rows

    def test_37_spotify_token_keyed_by_client(self):
        from unittest.mock import patch

        class FakeResp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"access_token": "tok-b", "expires_in": 3600}

        old_token = dict(web.SPOTIFY_TOKEN)
        web.SPOTIFY_TOKEN.update(
            {"access_token": "tok-a", "expires_at": web.time.time() + 3600,
             "client_id": "client-a"})
        try:
            with patch.object(web.requests, "post", return_value=FakeResp()) as post:
                token = web.spotify_access_token(
                    {"spotify_client_id": "client-b", "spotify_client_secret": "s"})
            self.assertEqual(token, "tok-b")
            self.assertTrue(post.called)
        finally:
            web.SPOTIFY_TOKEN.clear()
            web.SPOTIFY_TOKEN.update(old_token)

    def test_38_bad_numeric_config_does_not_crash(self):
        self.assertEqual(web._cfg_int({"workers": "abc"}, "workers", 4, 1, 8), 4)
        self.assertEqual(web._cfg_int({"workers": 99}, "workers", 4, 1, 8), 8)
        old = web.deezer_track_search
        web.deezer_track_search = lambda l: []
        try:
            match = web.match_music_track(
                {"title": "T", "artist": "A", "duration_sec": 10},
                {"review_threshold": "not-a-number", "use_spotify": False,
                 "use_youtube_music": False, "use_deezer": True,
                 "use_apple_music": False, "use_musicbrainz": False})
            self.assertIn("confidence", match)
        finally:
            web.deezer_track_search = old

    def test_39_settings_validation(self):
        s = web.Settings.from_dict({
            "workers": 99, "theme": "Bogus", "library_kind": "bogus",
            "review_threshold": -5, "schedule_time": "25:99",
            "spotify_client_secret": "supersecret", "unknown_key": 1})
        self.assertEqual(s.workers, 16)
        self.assertEqual(s.theme, "Dark")
        self.assertEqual(s.library_kind, "video")
        self.assertEqual(s.review_threshold, 0)
        self.assertEqual(s.schedule_time, "03:00")
        self.assertNotIn("supersecret", repr(s))
        self.assertNotIn("unknown_key", s.to_dict())

    def test_40_scheduler_due_checks(self):
        from datetime import datetime
        cfg = {"schedule_enabled": True, "schedule_time": "03:00"}
        due = datetime(2026, 12, 17, 3, 0)
        self.assertTrue(web.should_run_schedule(cfg, due, last_date="2026-12-16"))
        self.assertFalse(web.should_run_schedule(cfg, due, last_date="2026-12-17"))
        self.assertFalse(web.should_run_schedule(
            cfg, datetime(2026, 12, 17, 4, 0), last_date="2026-12-16"))
        self.assertFalse(web.should_run_schedule(
            {"schedule_enabled": False}, due, last_date=""))
        self.assertEqual(
            web.next_schedule(cfg, datetime(2026, 12, 17, 2, 0)), "2026-12-17 03:00")
        self.assertEqual(
            web.next_schedule(cfg, datetime(2026, 12, 17, 4, 0)), "2026-12-18 03:00")
        self.assertEqual(web.next_schedule({}, due), "")

    def test_41_undo_clear_and_confirm(self):
        old_rows = web.engine.all_results
        old_cache = dict(web.engine.scan_cache)
        row = {"filepath": r"C:\v\A.mkv", "title": "A", "matched": "A",
               "type": "Film", "providers": "", "provider_names": [],
               "streaming_names": [], "on_streaming": False,
               "needs_review": True, "match_confidence": 40}
        web.engine.all_results = [dict(row)]
        web.engine.scan_cache = {row["filepath"]: {"row": dict(row)}}
        web._CONFIRM_SNAPSHOT.clear()
        try:
            r = self.client.post("/api/results/confirm",
                                 json={"paths": [row["filepath"]]})
            self.assertEqual(r.get_json()["confirmed"], 1)
            self.assertFalse(web.engine.all_results[0]["needs_review"])
            r = self.client.post("/api/results/unconfirm", json={})
            self.assertEqual(r.get_json()["restored"], 1)
            self.assertTrue(web.engine.all_results[0]["needs_review"])
            self.assertEqual(web.engine.all_results[0]["match_confidence"], 40)

            self.client.post("/api/clear", json={"library": "video"})
            self.assertEqual(web.engine.all_results, [])
            r = self.client.post("/api/clear/undo")
            self.assertEqual(r.get_json()["restored"], 1)
            self.assertEqual(len(web.engine.all_results), 1)
        finally:
            web.engine.all_results = old_rows
            web.engine.scan_cache = old_cache
            web._CONFIRM_SNAPSHOT.clear()
            web._CLEAR_SNAPSHOT.update(kind=None, rows=None)

    def test_42_m3u_dbexport_confidence(self):
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{
            "filepath": r"C:\music\song.mp3", "title": "Song", "matched": "Song",
            "type": "Music", "artist": "Artist", "album": "Album",
            "duration_sec": 180, "match_confidence": 100,
            "provider_names": ["Spotify"], "streaming_names": ["Spotify"],
            "on_streaming": True,
            "music_providers": [{"name": "Spotify", "status": "found",
                                 "url": "https://open.spotify.com/track/abc"}]}]
        try:
            r = self.client.get("/api/export?fmt=m3u&library=music")
            self.assertEqual(r.status_code, 200)
            body = r.get_data(as_text=True)
            self.assertIn("#EXTM3U", body)
            self.assertIn("#EXTINF:180,Artist - Song", body)
            self.assertIn("# Spotify: https://open.spotify.com/track/abc", body)
            r = self.client.get("/api/db/export")
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.data.startswith(b"SQLite format 3"))
            data = self.client.get("/api/health?library=music").get_json()
            self.assertEqual(sum(data["confidence"].values()), 1)
            self.assertEqual(data["confidence"]["95-100"], 1)
        finally:
            web.MUSIC_ROWS = old_rows

    def test_43_artwork_proxy(self):
        from unittest.mock import patch

        class FakeResp:
            status_code = 200
            content = b"fake-image-bytes"
            headers = {"Content-Type": "image/jpeg"}

        url = "https://image.tmdb.org/t/p/w500/poster-test.jpg"
        with patch.object(web.requests, "get", return_value=FakeResp()) as get:
            r = self.client.get("/api/artwork?u=" + url)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.data, b"fake-image-bytes")
            r2 = self.client.get("/api/artwork?u=" + url)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(get.call_count, 1)  # second hit served from cache
        r = self.client.get("/api/artwork?u=https://evil.example/x.jpg")
        self.assertEqual(r.status_code, 400)

    def test_44_login_and_csrf(self):
        old_token = web.TOKEN
        old_rows = web.engine.all_results
        web.TOKEN = "sekret"
        client = web.app.test_client()
        try:
            self.assertEqual(client.get("/api/status").status_code, 401)
            self.assertEqual(
                client.post("/api/login", json={"token": "wrong"}).status_code, 401)
            r = client.post("/api/login", json={"token": "sekret"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(client.get("/api/status").status_code, 200)
            # cookie-auth POST without our custom header is rejected (CSRF)
            self.assertEqual(client.post("/api/clear", json={}).status_code, 403)
            r = client.post("/api/clear", json={},
                            headers={"X-Requested-With": "fetch"})
            self.assertEqual(r.status_code, 200)
        finally:
            web.TOKEN = old_token
            web.engine.all_results = old_rows

    def test_45_classifier_buckets(self):
        base = {"matched": "Film (2020)", "needs_review": False,
                "match_confidence": 95, "on_streaming": True,
                "streaming_names": ["Netflix"], "rent_buy_names": [],
                "providers": "Subscription: Netflix", "resolution": "1080p"}
        cfg = {"review_threshold": 70, "my_subscriptions": ["Netflix"],
               "subscriptions_only": True}
        self.assertEqual(web.classify_row(base, cfg)["decision"], "safe_to_delete")
        unsub = dict(base, streaming_names=["Hulu"], providers="Subscription: Hulu")
        self.assertEqual(web.classify_row(unsub, cfg)["decision"], "keep_local")
        rent = dict(base, on_streaming=False, streaming_names=[],
                    rent_buy_names=["Apple TV"], providers="Rent: Apple TV")
        self.assertEqual(web.classify_row(rent, cfg)["decision"], "rent_or_buy")
        low = dict(base, needs_review=True, match_confidence=40)
        self.assertEqual(web.classify_row(low, cfg)["decision"], "needs_review")
        locked = web.classify_row(base, cfg, {"locked": True})
        self.assertEqual(locked["decision"], "keep_local")
        err = dict(base, providers="TMDb error (429)")
        self.assertEqual(web.classify_row(err, cfg)["decision"], "error")
        fourk = dict(base, resolution="4K")
        self.assertIn("4K", web.classify_row(fourk, cfg)["quality_warning"])
        # All-services mode: unsubscribed streaming still counts as safe
        self.assertEqual(
            web.classify_row(unsub, dict(cfg, subscriptions_only=False))["decision"],
            "safe_to_delete")

    def test_46_decisions_and_candidates(self):
        old_rows = web.engine.all_results
        path = r"C:\v\Film (2020).mkv"
        row = {"filepath": path, "title": "Film", "matched": "Film (2020)",
               "type": "Film", "year": "2020", "providers": "Subscription: Netflix",
               "provider_names": ["Netflix"], "streaming_names": ["Netflix"],
               "rent_buy_names": [], "on_streaming": True, "tmdb_id": 42,
               "match_confidence": 95, "needs_review": False, "file_size": 100,
               "service_links": {}, "poster_path": "", "runtime": 100}
        web.engine.all_results = [dict(row)]
        web.engine.search_candidates = lambda *a, **k: [
            {"id": 42, "title": "Film", "year": "2020", "confidence": 95,
             "poster_path": "/p.jpg"},
            {"id": 43, "title": "Film Returns", "year": "2021", "confidence": 60,
             "poster_path": ""}]
        web.engine._cached_provider = lambda *a, **k: {
            "description": "Subscription: Netflix", "streaming": True,
            "names": ["Netflix"], "streaming_names": ["Netflix"],
            "rent_buy_names": [], "url": "https://tmdb.example/watch", "region": "GB"}
        try:
            data = self.client.get(
                "/api/candidates?library=video&path=" + path).get_json()
            self.assertEqual(len(data["candidates"]), 2)
            self.assertEqual(data["candidates"][0]["id"], "42")
            self.assertTrue(data["candidates"][0]["offers"])

            r = self.client.post("/api/decisions", json={
                "library": "video", "paths": [path], "decision": "keep_local"})
            self.assertEqual(r.get_json()["updated"], 1)
            rows = self.client.get("/api/results?library=video").get_json()
            self.assertTrue(rows[0]["user_locked"])
            self.assertEqual(rows[0]["decision"], "keep_local")

            r = self.client.post("/api/decisions/reject", json={
                "library": "video", "path": path, "candidate_id": "42"})
            self.assertTrue(r.get_json()["ok"])
            data = self.client.get(
                "/api/candidates?library=video&path=" + path).get_json()
            self.assertNotIn("42", [c["id"] for c in data["candidates"]])
            rows = self.client.get("/api/results?library=video").get_json()
            self.assertEqual(rows[0]["decision"], "needs_review")
        finally:
            web.engine.all_results = old_rows
            for attr in ("search_candidates", "_cached_provider"):
                if attr in web.engine.__dict__:
                    del web.engine.__dict__[attr]

    def test_47_quarantine_lifecycle(self):
        folder = os.path.join(BASE, "quarantine_test")
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, "film.mkv")
        with open(target, "wb") as fh:
            fh.write(b"x" * 1234)
        r = self.client.post("/api/quarantine", json={"paths": [target]})
        data = r.get_json()
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["bytes"], 1234)
        self.assertTrue(os.path.exists(target))
        r = self.client.post("/api/quarantine",
                             json={"paths": [target], "confirm": True})
        data = r.get_json()
        self.assertEqual(data["count"], 1)
        self.assertFalse(os.path.exists(target))
        r = self.client.post("/api/quarantine/undo",
                             json={"action_id": data["action_id"]})
        self.assertEqual(r.get_json()["restored"], 1)
        self.assertTrue(os.path.exists(target))

    def test_48_report_pdf_and_selected_export(self):
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{
            "filepath": r"C:\music\song.mp3", "title": "Song", "matched": "Song",
            "type": "Music", "artist": "Artist", "album": "Album", "year": "2020",
            "duration_sec": 180, "file_size": 1000, "match_confidence": 100,
            "needs_review": False, "on_streaming": True,
            "streaming_names": ["Spotify"], "provider_names": ["Spotify"],
            "rent_buy_names": [], "providers": "Spotify", "last_seen": "2026-12-01T10:00:00"}]
        try:
            data = self.client.get("/api/report?library=music").get_json()
            self.assertEqual(data["buckets"]["safe_to_delete"]["count"], 1)
            self.assertEqual(data["reclaimable_bytes"], 1000)
            r = self.client.get("/api/report/pdf?library=music")
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.data.startswith(b"%PDF"))
            self.assertIn(b"SAFE_TO_DELETE", r.data)
            r = self.client.post("/api/export/selected", json={
                "library": "music", "paths": [r"C:\music\song.mp3"]})
            self.assertEqual(r.status_code, 200)
            self.assertIn("Song", r.get_data(as_text=True))
        finally:
            web.MUSIC_ROWS = old_rows

    def test_49_recheck_bypasses_cache(self):
        folder = os.path.join(BASE, "recheck_music")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "Artist - Title.mp3")
        with open(path, "wb") as fh:
            fh.write(b"audio" * 10)
        calls = {"n": 0}
        old_deezer = web.deezer_track_search
        web.deezer_track_search = lambda l: (
            calls.__setitem__("n", calls["n"] + 1) or [{
                "title": "Title", "artist": "Artist", "album": "",
                "duration_sec": 10, "year": 2020, "url": "https://deezer.example/1",
                "external_id": "1", "artwork_url": "", "preview_url": "", "isrc": ""}])
        cfg = {"library_kind": "music", "folder": folder, "region": "GB",
               "workers": 1, "exclude_keywords": "", "use_spotify": False,
               "use_youtube_music": False, "use_deezer": True,
               "use_apple_music": False, "use_musicbrainz": False}
        try:
            web.scan_library_worker("music", cfg)
            first_calls = calls["n"]
            self.assertGreaterEqual(first_calls, 1)
            r = self.client.post("/api/recheck",
                                 json={"library": "music", "paths": [path], "cfg": cfg})
            self.assertEqual(r.get_json()["updated"], 1)
            self.assertGreater(calls["n"], first_calls)
        finally:
            web.deezer_track_search = old_deezer

    def test_50_candidates_confirm_video(self):
        old_rows = web.engine.all_results
        path = r"C:\v\Film (2020).mkv"
        row = {"filepath": path, "title": "Film", "matched": "Film (2020)",
               "type": "Film", "year": "2020", "providers": "",
               "provider_names": [], "streaming_names": [],
               "rent_buy_names": [], "on_streaming": False, "tmdb_id": 42,
               "match_confidence": 40, "needs_review": True, "file_size": 100,
               "service_links": {}, "poster_path": "", "runtime": 100}
        web.engine.all_results = [dict(row)]
        web.engine._fetch_tmdb_by_id = lambda *a, **k: {
            "id": 43, "title": "Film Returns", "year": "2021"}
        web.engine._cached_provider = lambda *a, **k: {
            "description": "Subscription: Netflix", "streaming": True,
            "names": ["Netflix"], "streaming_names": ["Netflix"],
            "rent_buy_names": [], "url": "https://tmdb.example/watch",
            "region": "GB"}
        web.engine._service_links = lambda *a, **k: {}
        try:
            r = self.client.post("/api/candidates/confirm", json={
                "library": "video", "path": path, "candidate_id": "43"})
            self.assertEqual(r.status_code, 200)
            data = r.get_json()
            self.assertTrue(data["ok"])
            self.assertEqual(data["matched"], "Film Returns (2021)")
            rows = self.client.get("/api/results?library=video").get_json()
            self.assertEqual(rows[0]["tmdb_id"], 43)
            self.assertFalse(rows[0]["needs_review"])
            self.assertEqual(rows[0]["match_confidence"], 100)
        finally:
            web.engine.all_results = old_rows
            for attr in ("_fetch_tmdb_by_id", "_cached_provider", "_service_links"):
                if attr in web.engine.__dict__:
                    del web.engine.__dict__[attr]

    def test_51_tmdb_credential_test(self):
        class FakeResponse:
            def __init__(self, status_code):
                self.status_code = status_code

        old_get = web.requests.get
        calls = {"n": 0}

        def fake_get(url, params=None, timeout=None):
            calls["n"] += 1
            self.assertEqual(timeout, 10)
            return FakeResponse(200 if params["api_key"] == "good-key" else 401)

        old_gai = web._orig_getaddrinfo
        try:
            web.requests.get = fake_get
            r = self.client.post("/api/credentials/test/tmdb",
                                 json={"api_key": "good-key"})
            self.assertTrue(r.get_json()["ok"])
            r = self.client.post("/api/credentials/test/tmdb",
                                 json={"api_key": "bad-key"})
            data = r.get_json()
            self.assertFalse(data["ok"])
            self.assertIn("rejected", data["message"])
            fake_jwt = "eyJhbGciOiJIUzI1NiJ9." + "a" * 80 + ".sig"
            r = self.client.post("/api/credentials/test/tmdb",
                                 json={"api_key": fake_jwt})
            self.assertIn("v4 Read Access Token", r.get_json()["message"])
            # Timeout surfaces quickly as a clear message, not a hang.
            def raising_get(*a, **k):
                raise web.requests.Timeout("slow")

            web.requests.get = raising_get
            r = self.client.post("/api/credentials/test/tmdb",
                                 json={"api_key": "good-key"})
            self.assertIn("Timed out", r.get_json()["message"])
        finally:
            web.requests.get = old_get
        # IPv4-first ordering keeps broken-IPv6 networks from stalling.
        try:
            web._orig_getaddrinfo = lambda *a, **k: [
                (web.socket.AF_INET6, web.socket.SOCK_STREAM, 6, "", ("::1", 443)),
                (web.socket.AF_INET, web.socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
            ]
            infos = web._getaddrinfo_ipv4_first("example.com", 443)
            self.assertEqual(infos[0][0], web.socket.AF_INET)
        finally:
            web._orig_getaddrinfo = old_gai

    def test_52_media_endpoint(self):
        target = os.path.join(BASE, "preview.mp3")
        with open(target, "wb") as fh:
            fh.write(b"0123456789abcdef")
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{"filepath": target, "title": "Preview",
                           "matched": "Preview", "type": "Music",
                           "file_size": 16}]
        try:
            r = self.client.get("/api/media?path=" + target)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.data, b"0123456789abcdef")
            r = self.client.get("/api/media?path=" + target,
                                headers={"Range": "bytes=4-7"})
            self.assertEqual(r.status_code, 206)
            self.assertEqual(r.data, b"4567")
            r = self.client.get("/api/media?path=" + os.path.join(BASE, "nope.mp3"))
            self.assertEqual(r.status_code, 404)
        finally:
            web.MUSIC_ROWS = old_rows

    def test_53_credentials_export_import(self):
        stored = web.load_config()
        stored["api_key"] = "tmdb-test-key"
        stored["spotify_client_id"] = "spot-id"
        web.save_config(stored)
        try:
            r = self.client.get("/api/credentials/export", headers={"X-Requested-With": "fetch"})
            self.assertEqual(r.status_code, 200)
            self.assertIn("attachment", r.headers.get("Content-Disposition", ""))
            data = r.get_json()
            self.assertEqual(data["keys"]["api_key"], "tmdb-test-key")
            self.assertEqual(data["keys"]["spotify_client_id"], "spot-id")
            r = self.client.post("/api/credentials/import", json={
                "keys": {"api_key": "new-tmdb-key", "spotify_client_id": "",
                         "bogus_key": "ignored"}})
            data = r.get_json()
            self.assertTrue(data["ok"])
            self.assertIn("api_key", data["imported"])
            self.assertNotIn("spotify_client_id", data["imported"])
            data = self.client.get("/api/credentials/export", headers={"X-Requested-With": "fetch"}).get_json()
            self.assertEqual(data["keys"]["api_key"], "new-tmdb-key")
            self.assertEqual(data["keys"]["spotify_client_id"], "spot-id")
            # Env-managed keys win and are reported as skipped.
            with unittest.mock.patch.dict(
                    os.environ, {"STREAMCHECK_TMDB_API_KEY": "env-key"}):
                r = self.client.post("/api/credentials/import", json={
                    "keys": {"api_key": "another-key"}})
                self.assertIn("api_key", r.get_json()["skipped_env"])
        finally:
            web.save_config(stored)

    def test_54_analysis_facets_files_plot(self):
        old_rows = web.MUSIC_ROWS
        base = {"type": "Music", "artist": "Artist", "album": "Album",
                "year": 2020, "needs_review": False, "on_streaming": True}
        web.MUSIC_ROWS = [
            dict(base, filepath=r"C:\m\a.mp3", title="A", matched="A",
                 codec="MP3", bitrate=192000, duration_sec=180,
                 file_size=4 * 1024 * 1024),
            dict(base, filepath=r"C:\m\b.mp3", title="B", matched="B",
                 codec="MP3", bitrate=320000, duration_sec=240,
                 file_size=9 * 1024 * 1024),
            dict(base, filepath=r"C:\m\c.flac", title="C", matched="C",
                 codec="FLAC", bitrate=900000, duration_sec=200,
                 file_size=25 * 1024 * 1024),
        ]
        try:
            data = self.client.get("/api/analysis?library=music").get_json()
            self.assertEqual(data["total"], 3)
            codec = {f["value"]: f["count"] for f in data["facets"]["codec"]}
            self.assertEqual(codec["MP3"], 2)
            self.assertEqual(codec["FLAC"], 1)
            container = {f["value"]: f["count"]
                         for f in data["facets"]["container"]}
            self.assertEqual(container["MP3"], 2)
            self.assertEqual(container["FLAC"], 1)
            grade = web._quality_grade(
                web.media_quality_score(web.MUSIC_ROWS[2], "music"))
            r = self.client.get(
                "/api/analysis/files?library=music&dim=codec&value=MP3")
            data = r.get_json()
            self.assertEqual(data["total"], 2)
            self.assertTrue(all(f["filepath"].endswith(".mp3")
                                for f in data["files"]))
            r = self.client.get(
                "/api/analysis/files?library=music&dim=quality_grade&value=" + grade)
            self.assertGreaterEqual(r.get_json()["total"], 1)
            r = self.client.get(
                "/api/analysis/plot?library=music&x=duration_sec&y=file_size")
            data = r.get_json()
            self.assertEqual(data["total"], 3)
            self.assertEqual(len(data["points"]), 3)
        finally:
            web.MUSIC_ROWS = old_rows

    def test_55_analysis_probe_without_ffprobe_file(self):
        target = os.path.join(BASE, "not-media.mp3")
        with open(target, "wb") as fh:
            fh.write(b"not real audio")
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{"filepath": target, "title": "Fake",
                           "matched": "Fake", "type": "Music",
                           "file_size": 14, "codec": "MP3"}]
        try:
            r = self.client.post("/api/analysis/probe", json={
                "library": "music", "paths": [target]})
            if web.shutil_which("ffprobe"):
                self.assertTrue(r.get_json()["ok"])
                self.assertEqual(r.get_json()["probed"], 0)
                self.assertEqual(r.get_json()["failed"], 1)
            else:
                self.assertEqual(r.status_code, 400)
        finally:
            web.MUSIC_ROWS = old_rows

    def test_56_new_themes_validate(self):
        for theme in ("Glass", "Industrial", "Blueprint"):
            r = self.client.post("/api/config", json={"theme": theme})
            self.assertTrue(r.get_json()["ok"])
            data = self.client.get("/api/config").get_json()
            self.assertEqual(data["theme"], theme)
        self.client.post("/api/config", json={"theme": "Dark"})

    def test_57_frontend_v3_hooks(self):
        js = open(os.path.join(ROOT, "source", "static", "app.js"),
                  encoding="utf-8").read()
        css = open(os.path.join(ROOT, "source", "static", "app.css"),
                   encoding="utf-8").read()
        self.assertIn("justwatch.com", js)
        self.assertIn("PLATFORM_SEARCH", js)
        self.assertIn("showAnalyser", js)
        self.assertIn("/api/credentials/export", js)
        for theme in ("glass", "industrial", "blueprint"):
            self.assertIn(f'data-theme="{theme}"', css)

    def test_58_scan_progress_publishing(self):
        folder = os.path.join(BASE, "collect_progress")
        os.makedirs(folder, exist_ok=True)
        for i in range(205):
            open(os.path.join(folder, f"Film{i:03d}.mkv"), "wb").close()
        files = web.collect_files({"source": "Folder", "folder": folder,
                                   "exclude_keywords": ""})
        self.assertEqual(len(files), 205)
        # Collect progress is published to STATE every 200 files found.
        self.assertGreaterEqual(web.STATE["current"], 200)
        self.assertIn("Collecting files", web.STATE["message"])
        js = open(os.path.join(ROOT, "source", "static", "app.js"),
                  encoding="utf-8").read()
        tpl = open(os.path.join(ROOT, "source", "templates", "index.html"),
                   encoding="utf-8").read()
        self.assertIn("/api/status", js)  # poll fallback keeps UI fresh
        self.assertIn("scanProgressLine", tpl)

    def test_59_optimizer_removed_and_counter_reset(self):
        # Optimizer feature is gone: no route, no UI hooks.
        r = self.client.get("/api/optimizer")
        self.assertEqual(r.status_code, 404)
        js = open(os.path.join(ROOT, "source", "static", "app.js"),
                  encoding="utf-8").read()
        tpl = open(os.path.join(ROOT, "source", "templates", "index.html"),
                   encoding="utf-8").read()
        css = open(os.path.join(ROOT, "source", "static", "app.css"),
                   encoding="utf-8").read()
        self.assertNotIn("showOptimizer", js)
        self.assertNotIn("optimizeBtn", tpl)
        self.assertNotIn("priceRows", tpl)
        # Progress text wraps inside its box instead of overflowing.
        self.assertIn("#scanProgressLine", css)
        self.assertIn("overflow-wrap: anywhere", css)
        # Process counter resets to 0 (regression: 1291/1113 overflow).
        src = open(os.path.join(ROOT, "source", "StreamCheckWeb.py"),
                   encoding="utf-8").read()
        self.assertIn("current=0, total=len(units)", src)

    def test_60_review_fixes(self):
        # Quality facet label never exceeds 100.
        perfect = {"filepath": r"C:\v\Perfect.mkv", "codec": "hevc",
                   "resolution": "2160p", "file_size": 20 * 1024**3,
                   "runtime": 7200, "video_bitrate": 25_000_000,
                   "audio_codecs": ["dts"], "audio_bitrate": 768000,
                   "type": "Film"}
        self.assertEqual(web.media_quality_score(perfect, "video"), 100)
        vals = web.row_analysis_values(perfect, "video")
        self.assertEqual(vals["quality_score"], ["100"])
        # Music codec labels strip the embedded bitrate ("MP3 192 kbps").
        mrow = {"filepath": r"C:\m\a.mp3", "codec": "MP3 192 kbps",
                "bitrate": 192000, "duration_sec": 180, "file_size": 1000}
        self.assertEqual(web.row_analysis_values(mrow, "music")["codec"], ["MP3"])
        # Credential export requires the fetch header.
        self.assertEqual(self.client.get("/api/credentials/export").status_code, 403)
        # Long non-JWT TMDb keys are rejected, not mislabeled as v4 tokens.
        class FakeResponse:
            status_code = 401

        old_get = web.requests.get
        web.requests.get = lambda *a, **k: FakeResponse()
        try:
            r = self.client.post("/api/credentials/test/tmdb",
                                 json={"api_key": "x" * 70})
            self.assertIn("rejected", r.get_json()["message"])
            self.assertNotIn("v4", r.get_json()["message"])
        finally:
            web.requests.get = old_get
        # Probe endpoint chunks with offset/limit.
        if web.shutil_which("ffprobe"):
            old_rows = web.MUSIC_ROWS
            targets = []
            for i in range(3):
                p = os.path.join(BASE, f"probe{i}.mp3")
                with open(p, "wb") as fh:
                    fh.write(b"fake")
                targets.append(p)
            web.MUSIC_ROWS = [{"filepath": p, "title": "F", "matched": "F",
                               "type": "Music", "file_size": 4,
                               "codec": "MP3"} for p in targets]
            try:
                r = self.client.post("/api/analysis/probe", json={
                    "library": "music", "offset": 0, "limit": 2}).get_json()
                self.assertFalse(r["done"])
                self.assertEqual(r["next_offset"], 2)
                self.assertEqual(r["total"], 3)
                r = self.client.post("/api/analysis/probe", json={
                    "library": "music", "offset": 2, "limit": 2}).get_json()
                self.assertTrue(r["done"])
            finally:
                web.MUSIC_ROWS = old_rows

    def test_61_cancel_keeps_previous_results(self):
        stored_calls = []

        def fake_process(unit, cfg, index, total):
            if index == 2:
                web.engine.cancel_event.set()
            return {"filepath": unit, "title": unit}

        adapter = web.LibraryAdapter(
            kind="music",
            collect=lambda cfg: ["a.mp3", "b.mp3", "c.mp3"],
            process=fake_process,
            error_row=lambda u, c, e: {"filepath": str(u)},
            mark_duplicates=lambda rows: None,
            store=lambda rows: stored_calls.append(list(rows)),
            save_cache=lambda: None,
            load_cache=lambda cfg: None,
        )
        old_get_adapter = web.get_adapter
        old_state = {k: web.STATE.get(k) for k in
                     ("scanning", "message", "current", "total")}
        web.get_adapter = lambda kind: adapter
        try:
            web.scan_pipeline(adapter, {"library_kind": "music", "workers": 1,
                                        "source": "Folder"})
            self.assertEqual(stored_calls, [])
            self.assertTrue(web.STATE["message"].startswith("Cancelled"))
            self.assertFalse(web.STATE["scanning"])
        finally:
            web.get_adapter = old_get_adapter
            web.STATE.update(old_state)
            web.engine.cancel_event.clear()
            web.PAUSE_EVENT.set()

    def test_65_scan_speed_defaults(self):
        self.assertEqual(
            web.Settings.from_dict({"requests_per_minute": 60}).requests_per_minute, 240)
        self.assertEqual(web.Settings.from_dict({"workers": 99}).workers, 16)
        self.assertFalse(web.Settings.from_dict({}).enrich_details)
        # ffprobe tags are only consulted when cheap matching is weak.
        old_search = web.ORIGINAL_SEARCH_CANDIDATES
        old_probe = web.ffprobe_tags
        calls = []
        web.ffprobe_tags = lambda p: calls.append(p) or {"imdb": "tt0000001"}
        web.CURRENT_CFG["cfg"] = {"use_tvmaze": False, "review_threshold": 70}
        try:
            web.ORIGINAL_SEARCH_CANDIDATES = lambda *a, **k: [
                {"id": 1, "title": "Film", "year": "2020"}]
            result = web.enhanced_search("", "Film", "movie", year="2020",
                                         filepath="x.mkv")
            self.assertIsNotNone(result)
            self.assertEqual(calls, [])
            web.ORIGINAL_SEARCH_CANDIDATES = lambda *a, **k: [
                {"id": 2, "title": "Completely Different ZZZ", "year": "1999"}]
            result = web.enhanced_search("", "Film", "movie", year="2020",
                                         filepath="x.mkv")
            self.assertEqual(len(calls), 1)
        finally:
            web.ORIGINAL_SEARCH_CANDIDATES = old_search
            web.ffprobe_tags = old_probe
            web.CURRENT_CFG["cfg"] = {}

    def test_66_codec_filter_and_artist_sort(self):
        old_rows = web.MUSIC_ROWS
        base = {"type": "Music", "matched": "", "duration_sec": 100,
                "file_size": 10, "needs_review": False, "on_streaming": True}
        web.MUSIC_ROWS = [
            dict(base, filepath=r"C:\m\1.mp3", title="One", matched="One",
                 artist="Zebra", codec="MP3 192 kbps"),
            dict(base, filepath=r"C:\m\2.flac", title="Two", matched="Two",
                 artist="Alpha", codec="FLAC"),
            dict(base, filepath=r"C:\m\3.mp3", title="Tre", matched="Tre",
                 artist="Middle", codec="MP3 320 kbps"),
        ]
        try:
            rows = self.client.get(
                "/api/results?library=music&codec=FLAC").get_json()
            self.assertEqual([r["title"] for r in rows], ["Two"])
            rows = self.client.get(
                "/api/results?library=music&codec=MP3").get_json()
            self.assertEqual(len(rows), 2)
            rows = self.client.get(
                "/api/results?library=music&sort=artist&dir=1").get_json()
            self.assertEqual([r["artist"] for r in rows],
                             ["Alpha", "Middle", "Zebra"])
        finally:
            web.MUSIC_ROWS = old_rows

    def test_67_frontend_v32_hooks(self):
        js = open(os.path.join(ROOT, "source", "static", "app.js"),
                  encoding="utf-8").read()
        tpl = open(os.path.join(ROOT, "source", "templates", "index.html"),
                   encoding="utf-8").read()
        self.assertIn("utilityView", tpl)
        self.assertIn("function showUtility", js)
        self.assertIn("closeUtility", js)
        self.assertIn('id="codecFilter"', tpl)
        self.assertIn("updateCodecOptions", js)
        self.assertIn('value="artist:1"', tpl)
        self.assertIn("openDelete", js)
        self.assertIn("analyserAudio", js)
        self.assertIn("playAnalyserFile", js)
        # Selecting a facet scrolls the results panel into view (regression:
        # the list loaded below the fold and looked broken).
        self.assertIn('box.scrollIntoView({ behavior: "smooth", block: "start" })', js)

    def test_62_service_filter_population(self):
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [
            {"filepath": r"C:\m\a.mp3", "title": "A", "matched": "A",
             "type": "Music", "streaming_names": ["Spotify", "Deezer"],
             "provider_names": ["Spotify", "Deezer"], "rent_buy_names": [],
             "music_providers": [{"name": "YouTube Music", "status": "found"}],
             "file_size": 10},
            {"filepath": r"C:\m\b.mp3", "title": "B", "matched": "B",
             "type": "Music", "streaming_names": ["Apple Music"],
             "provider_names": ["Apple Music"], "rent_buy_names": [],
             "file_size": 10},
        ]
        old_kind = web.STATE.get("library_kind")
        web.STATE["library_kind"] = "music"
        try:
            web._EXTRAS_CACHE.update(at=0.0, data={})
            services = web._status_extras()["services"]
            for expected in ("Spotify", "Deezer", "YouTube Music", "Apple Music"):
                self.assertIn(expected, services)
            r = self.client.get("/api/status").get_json()
            self.assertIn("Spotify", r["services"])
            # Backend service filter actually filters rows.
            rows = self.client.get(
                "/api/results?library=music&service=Spotify").get_json()
            self.assertEqual(len(rows), 1)
        finally:
            web.MUSIC_ROWS = old_rows
            web.STATE["library_kind"] = old_kind

    def test_63_delete_file_flow(self):
        target = os.path.join(BASE, "delete_me.mp3")
        with open(target, "wb") as fh:
            fh.write(b"x" * 123)
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{"filepath": target, "title": "Del",
                           "matched": "Del", "type": "Music",
                           "file_size": 123, "codec": "MP3"}]
        try:
            r = self.client.post("/api/delete", json={"paths": [target]})
            data = r.get_json()
            self.assertTrue(data["dry_run"])
            self.assertEqual(data["count"], 1)
            self.assertTrue(os.path.exists(target))
            r = self.client.post("/api/delete", json={
                "paths": [target], "confirm": True})
            data = r.get_json()
            self.assertEqual(data["count"], 1)
            self.assertFalse(os.path.exists(target))
            self.assertEqual(web.MUSIC_ROWS, [])
            r = self.client.get("/api/results?library=music").get_json()
            self.assertEqual(r, [])
        finally:
            web.MUSIC_ROWS = old_rows

    def test_64_results_export_import(self):
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{"filepath": r"C:\m\a.mp3", "title": "A",
                           "matched": "A", "type": "Music",
                           "file_size": 10, "codec": "MP3"}]
        try:
            # Header required, like credentials export.
            self.assertEqual(self.client.get("/api/results/export").status_code, 403)
            r = self.client.get("/api/results/export",
                                headers={"X-Requested-With": "fetch"})
            self.assertEqual(r.status_code, 200)
            payload = r.get_json()
            self.assertEqual(len(payload["libraries"]["music"]), 1)
            # Import replaces the library with the payload's rows.
            payload["libraries"]["music"] = [
                {"filepath": r"C:\m\imported.mp3", "title": "Imp",
                 "matched": "Imp", "type": "Music", "file_size": 5}]
            payload["libraries"]["video"] = []
            r = self.client.post("/api/results/import", json=payload)
            self.assertTrue(r.get_json()["ok"])
            self.assertEqual(r.get_json()["counts"]["music"], 1)
            rows = self.client.get("/api/results?library=music").get_json()
            self.assertEqual(rows[0]["filepath"], r"C:\m\imported.mp3")
            # Bad payloads are rejected.
            r = self.client.post("/api/results/import", json={"nope": 1})
            self.assertEqual(r.status_code, 400)
        finally:
            web.MUSIC_ROWS = old_rows

    def test_75_video_duplicates_grouping(self):
        def film(path, tmdb, res="1080p", size=100):
            return {"filepath": path, "matched": "Aliens (1986)",
                    "title": "Aliens", "year": "1986", "type": "Film",
                    "tmdb_id": tmdb, "resolution": res, "file_size": size}
        rows = [
            film(r"W:\Films\Aliens (1986)\Aliens (1986).avi", 679, "480p", 100),
            film(r"W:\Films\Aliens2\Aliens (1986).mkv", 679, "1080p", 4000),
            # Same title+year but a different (wrong) TMDb id: still grouped.
            film(r"W:\Films\Aliens alt\Aliens (1986).mkv", 999999, "720p", 2000),
            {"filepath": r"W:\TV\Show\S01E01.mkv", "matched": "Show (2020)",
             "title": "Show", "year": "2020", "type": "TV", "tmdb_id": 55,
             "season": 1, "episodes": [1], "resolution": "1080p", "file_size": 100},
            {"filepath": r"W:\TV\Show\S01E02.mkv", "matched": "Show (2020)",
             "title": "Show", "year": "2020", "type": "TV", "tmdb_id": 55,
             "season": 1, "episodes": [2], "resolution": "1080p", "file_size": 100},
        ]
        web.engine._mark_duplicates(rows)
        self.assertTrue(all(r["duplicate"] for r in rows[:3]))
        self.assertTrue(rows[1]["duplicate_best"])
        self.assertFalse(rows[3]["duplicate"])
        self.assertFalse(rows[4]["duplicate"])

    def test_68_open_folder_and_analyser_bulk_hooks(self):
        # "folder" opens Explorer with the file selected (Windows).
        target = os.path.join(BASE, "open_me.mp3")
        with open(target, "wb") as fh:
            fh.write(b"x")
        calls = []
        old_startfile = getattr(web.os, "startfile", None)
        if old_startfile is not None:
            web.os.startfile = lambda p: calls.append(p)
        try:
            r = self.client.post("/api/open", json={
                "target": target, "kind": "folder"})
            self.assertTrue(r.get_json()["ok"])
            if old_startfile is not None:
                self.assertEqual(calls, [os.path.dirname(target)])
        finally:
            if old_startfile is not None:
                web.os.startfile = old_startfile
        js = open(os.path.join(ROOT, "source", "static", "app.js"),
                  encoding="utf-8").read()
        css = open(os.path.join(ROOT, "source", "static", "app.css"),
                   encoding="utf-8").read()
        self.assertIn("anaBulkBar", js)
        self.assertIn("ana-check", js)
        self.assertIn("analyserTopBtn", js)
        # Results panel is no longer a nested scroll trap.
        self.assertNotIn("max-height: 300px", css)
        # The utility view itself is the scroller (height constrained to the
        # layout row), so wheel + Back-to-top actually work.
        self.assertIn("body[data-step=\"2\"].utility-open #utilityView", css)
        self.assertRegex(css, r"#utilityView\s*\{[^}]*height:\s*100%")

    def test_69_audit_fixes(self):
        # Server test with no URL fails fast with a clean message (HTTP 200).
        r = self.client.post("/api/server/test", json={
            "kind": "Plex", "url": "", "token": ""})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["ok"])
        self.assertIn("valid server URL", r.get_json()["message"])
        # Status services honour the requested library.
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{"filepath": r"C:\m\a.mp3", "title": "A",
                           "matched": "A", "type": "Music",
                           "provider_names": ["Spotify"],
                           "streaming_names": ["Spotify"], "file_size": 1}]
        try:
            r = self.client.get("/api/status?library=music").get_json()
            self.assertIn("Spotify", r["services"])
        finally:
            web.MUSIC_ROWS = old_rows
        # Frontend audit fixes are present.
        js = open(os.path.join(ROOT, "source", "static", "app.js"),
                  encoding="utf-8").read()
        self.assertIn("rent-or-buy only right now", js)
        self.assertIn("Nothing is marked Keep Local yet", js)
        self.assertIn("queueFilterTimer", js)
        self.assertIn("Enter both the Client ID and Client Secret.", js)

    def test_70_provider_grouping_and_import_primary(self):
        self.assertEqual(web.provider_group("Netflix Standard with Ads"), "Netflix")
        self.assertEqual(web.provider_group("Amazon Prime Video with Ads"), "Prime Video")
        self.assertEqual(web.provider_group("Amazon Prime Video"), "Prime Video")
        rows = [{"streaming_names": ["Netflix", "Netflix Standard with Ads",
                                     "Amazon Prime Video", "Prime Video"]}]
        self.assertEqual(web.all_services(rows), ["Netflix", "Prime Video"])
        row = {"filepath": r"C:\v\Film.mkv", "title": "Film", "matched": "Film",
               "type": "Film", "streaming_names": ["Netflix Standard with Ads"],
               "rent_buy_names": [], "on_streaming": True,
               "match_confidence": 95, "needs_review": False,
               "providers": "Netflix Standard with Ads"}
        cfg = {"my_subscriptions": ["Netflix"], "subscriptions_only": True,
               "review_threshold": 70}
        self.assertEqual(web.classify_row(row, cfg)["decision"], "safe_to_delete")
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{"filepath": r"C:\m\a.mp3", "title": "A",
                           "matched": "A", "type": "Music", "file_size": 1}]
        try:
            r = self.client.get(
                "/api/results/export?library=music",
                headers={"X-Requested-With": "fetch"})
            self.assertEqual(r.get_json()["primary_library"], "music")
            payload = {"primary_library": "music",
                       "libraries": {"music": [
                           {"filepath": r"C:\m\b.mp3", "title": "B",
                            "matched": "B", "type": "Music", "file_size": 1}],
                           "video": []}}
            r = self.client.post("/api/results/import", json=payload)
            self.assertEqual(r.get_json()["primary_kind"], "music")
        finally:
            web.MUSIC_ROWS = old_rows
        js = open(os.path.join(ROOT, "source", "static", "app.js"),
                  encoding="utf-8").read()
        self.assertIn("analyserVideo", js)
        self.assertIn("pendingUrlService", js)
        self.assertIn("providerGroup", js)

    def test_78_play_count_sort_and_smart_delete_hook(self):
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [
            {"filepath": r"C:\m\1.mp3", "title": "Low", "matched": "Low",
             "type": "Music", "file_size": 1, "play_count": 1},
            {"filepath": r"C:\m\2.mp3", "title": "High", "matched": "High",
             "type": "Music", "file_size": 1, "play_count": 42},
        ]
        try:
            rows = self.client.get(
                "/api/results?library=music&sort=play_count&dir=-1").get_json()
            self.assertEqual(rows[0]["title"], "High")
        finally:
            web.MUSIC_ROWS = old_rows
        tpl = open(os.path.join(ROOT, "source", "templates", "index.html"),
                   encoding="utf-8").read()
        js = open(os.path.join(ROOT, "source", "static", "app.js"),
                  encoding="utf-8").read()
        self.assertIn('value="play_count:-1"', tpl)
        self.assertIn("deleteSmartBtn", js)

    def test_79_undo_skips_occupied_original_path(self):
        target = os.path.join(BASE, "occupied.mp3")
        with open(target, "wb") as fh:
            fh.write(b"abc")
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{"filepath": target, "title": "O", "matched": "O",
                           "type": "Music", "file_size": 3}]
        try:
            data = self.client.post("/api/quarantine", json={
                "paths": [target], "confirm": True}).get_json()
            with open(target, "wb") as fh:
                fh.write(b"new file")
            r = self.client.post("/api/quarantine/undo", json={
                "action_id": data["action_id"]})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["restored"], 0)
            with open(target, "rb") as fh:
                self.assertEqual(fh.read(), b"new file")
        finally:
            web.MUSIC_ROWS = old_rows

    def test_77_quarantine_row_removal_and_zero_byte(self):
        # Zero-byte files classify as errors, never Safe to Delete.
        row = {"filepath": r"C:\m\empty.mp3", "title": "Empty",
               "matched": "Empty", "type": "Music", "file_size": 0,
               "streaming_names": ["Spotify"], "providers": "Spotify",
               "match_confidence": 100, "needs_review": False}
        self.assertEqual(web.classify_row(row, {})["decision"], "error")
        # Quarantine removes the row; undo restores file + row.
        target = os.path.join(BASE, "quar_me.mp3")
        with open(target, "wb") as fh:
            fh.write(b"1234567890")
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{"filepath": target, "title": "Q", "matched": "Q",
                           "type": "Music", "file_size": 10, "codec": "MP3",
                           "streaming_names": ["Spotify"],
                           "provider_names": ["Spotify"]}]
        web.MUSIC_CACHE[target] = {"row": dict(web.MUSIC_ROWS[0])}
        try:
            r = self.client.post("/api/quarantine", json={
                "paths": [target], "confirm": True})
            data = r.get_json()
            self.assertEqual(data["count"], 1)
            self.assertFalse(os.path.exists(target))
            self.assertEqual(web.MUSIC_ROWS, [])
            r = self.client.post("/api/quarantine/undo", json={
                "action_id": data["action_id"]})
            self.assertEqual(r.get_json()["restored"], 1)
            self.assertTrue(os.path.exists(target))
            self.assertEqual(len(web.MUSIC_ROWS), 1)
        finally:
            web.MUSIC_ROWS = old_rows
            web.MUSIC_CACHE.pop(target, None)

    def test_76_audit_cache_and_watch_gating(self):
        # Orphan cache: force-compute finds missing, cached read is instant.
        present = os.path.join(BASE, "present.mp3")
        with open(present, "wb") as fh:
            fh.write(b"x")
        rows = [{"filepath": present}, {"filepath": os.path.join(BASE, "gone.mp3")}]
        paths, ready = web._orphan_paths("music", rows, force=True)
        self.assertTrue(ready)
        self.assertEqual(paths, {rows[1]["filepath"]})
        # Unwatched/stale counts are video-only in the report.
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{"filepath": present, "title": "A", "matched": "A",
                           "type": "Music", "file_size": 1, "watched": False}]
        try:
            r = self.client.get("/api/report?library=music").get_json()
            self.assertEqual(r["unwatched"], 0)
            rows = self.client.get(
                "/api/results?library=music&queue=unwatched").get_json()
            self.assertEqual(rows, [])
        finally:
            web.MUSIC_ROWS = old_rows

    def test_72_snapshots_changes_and_reconcile(self):
        # Snapshot pruning keeps newest 2; diff detects provider changes.
        web.DB.put_snapshot("music", {"taken_at": "2026-01-01T00:00:00",
                                      "count": 1, "bytes": 1,
                                      "files": {r"C:\m\a.mp3": {"providers": ["Spotify"], "decision": "keep_local", "size": 1}}})
        web.DB.put_snapshot("music", {"taken_at": "2026-01-02T00:00:00",
                                      "count": 1, "bytes": 1,
                                      "files": {r"C:\m\a.mp3": {"providers": ["Deezer"], "decision": "safe_to_delete", "size": 1}}})
        snaps = web.DB.load_snapshots("music")
        self.assertEqual(len(snaps), 2)
        prev = web._previous_snapshot_files("music")
        row = {"filepath": r"C:\m\a.mp3", "streaming_names": ["Deezer"],
               "decision": "safe_to_delete", "file_size": 1}
        # Previous snapshot has Spotify, current row Deezer -> changed.
        self.assertTrue(web._row_availability_changed(row, "music", prev))
        row2 = dict(row, streaming_names=["Spotify"], decision="keep_local")
        self.assertFalse(web._row_availability_changed(row2, "music", prev))
        # Moved-file reconciliation carries the cache entry to the new path.
        old_path = os.path.join(BASE, "oldname.mp3")
        new_path = os.path.join(BASE, "sub", "oldname.mp3")
        os.makedirs(os.path.dirname(new_path), exist_ok=True)
        with open(new_path, "wb") as fh:
            fh.write(b"12345")
        old_cache = dict(web.MUSIC_CACHE)
        try:
            web.MUSIC_CACHE.clear()
            web.MUSIC_CACHE[old_path] = {"row": {"filepath": old_path,
                                                 "title": "Moved",
                                                 "file_size": 5}}
            web.DB.put_item("music", old_path, web.MUSIC_CACHE[old_path])
            web._reconcile_moved_files("music", [new_path])
            self.assertIn(new_path, web.MUSIC_CACHE)
            self.assertNotIn(old_path, web.MUSIC_CACHE)
            self.assertEqual(web.MUSIC_CACHE[new_path]["row"]["filepath"], new_path)
        finally:
            web.MUSIC_CACHE.clear()
            web.MUSIC_CACHE.update(old_cache)

    def test_73_wanted_and_jobs(self):
        r = self.client.post("/api/wanted", json={
            "title": "Wanted Film", "kind": "video", "year": "2024"})
        self.assertTrue(r.get_json()["ok"])
        wid = r.get_json()["id"]
        items = self.client.get("/api/wanted?library=video").get_json()["items"]
        self.assertTrue(any(i["id"] == wid for i in items))
        r = self.client.delete(f"/api/wanted/{wid}")
        self.assertTrue(r.get_json()["ok"])
        items = self.client.get("/api/wanted?library=video").get_json()["items"]
        self.assertFalse(any(i["id"] == wid for i in items))
        # Job lifecycle: verify on an empty kind completes quickly.
        old_rows = web.MUSIC_ROWS
        target = os.path.join(BASE, "verify_me.mp3")
        with open(target, "wb") as fh:
            fh.write(b"not audio")
        web.MUSIC_ROWS = [{"filepath": target, "title": "V", "matched": "V",
                           "type": "Music", "file_size": 9, "codec": "MP3"}]
        try:
            r = self.client.post("/api/jobs", json={
                "type": "verify", "library": "music", "paths": [target]})
            self.assertTrue(r.get_json()["ok"])
            job_id = r.get_json()["job"]["id"]
            import time as _time
            for _ in range(100):
                job = self.client.get(f"/api/jobs/{job_id}").get_json()["job"]
                if job["status"] != "running":
                    break
                _time.sleep(0.1)
            self.assertEqual(job["status"], "done")
            self.assertEqual(web.MUSIC_ROWS[0].get("integrity_status"), "corrupt")
        finally:
            web.MUSIC_ROWS = old_rows

    def test_74_multi_root_and_upgrades(self):
        root_a = os.path.join(BASE, "rootA")
        root_b = os.path.join(BASE, "rootB")
        for root, name in ((root_a, "One.mp3"), (root_b, "Two.mp3")):
            os.makedirs(root, exist_ok=True)
            with open(os.path.join(root, name), "wb") as fh:
                fh.write(b"x")
        files = web.collect_library_files(
            {"folders": [root_a, root_b], "exclude_keywords": ""}, "music")
        self.assertEqual(len(files), 2)
        # Settings normalizes ";"-joined legacy folder into folders list.
        s = web.Settings.from_dict({"folder": root_a + ";" + root_b})
        self.assertEqual(s.folders, [root_a, root_b])
        # Upgrade gate flags below-bar music bitrates only.
        cfg = {"upgrade_min_bitrate_kbps": 256}
        low = {"bitrate": 128000, "file_size": 1, "filepath": r"C:\m\a.mp3"}
        high = {"bitrate": 320000, "file_size": 1, "filepath": r"C:\m\b.mp3"}
        self.assertTrue(web._is_upgrade_candidate(low, "music", cfg))
        self.assertFalse(web._is_upgrade_candidate(high, "music", cfg))

    def test_71_streaming_service_filter_and_manual_search(self):
        self.assertEqual(
            web.provider_group("Amazon Prime Video Free with Ads"), "Prime Video")
        self.assertEqual(web.provider_group("Prime Video with Ads"), "Prime Video")
        old_rows = web.MUSIC_ROWS
        web.MUSIC_ROWS = [{"filepath": r"C:\m\a.mp3", "title": "A",
                           "matched": "A", "type": "Music", "file_size": 1,
                           "streaming_names": ["BBC iPlayer"],
                           "provider_names": ["BBC iPlayer", "Prime Video"]}]
        try:
            rows = self.client.get(
                "/api/results?library=music&service=Prime+Video").get_json()
            self.assertEqual(rows, [])
            rows = self.client.get(
                "/api/results?library=music&service=BBC+iPlayer").get_json()
            self.assertEqual(len(rows), 1)
        finally:
            web.MUSIC_ROWS = old_rows
        # Manual-correction search uses the supplied query, not the row title.
        old_results = web.engine.all_results
        seen = {}
        web.engine.all_results = [{"filepath": r"C:\v\Wrong (1999).mkv",
                                   "title": "Wrong", "matched": "Wrong (1999)",
                                   "type": "Film", "year": "1999",
                                   "tmdb_id": 1, "match_confidence": 40,
                                   "needs_review": True, "file_size": 10}]
        old_search = web.engine.search_candidates
        web.engine.search_candidates = lambda k, t, mt, year=None, limit=5: (
            seen.update(title=t, year=year, media_type=mt) or
            [{"id": 99, "title": "Right Title", "year": "2001",
              "confidence": 90, "poster_path": ""}])
        try:
            r = self.client.get(
                "/api/candidates?library=video&path=" +
                r"C:\v\Wrong (1999).mkv" + "&q=Right+Title&year=2001")
            self.assertEqual(seen["title"], "Right Title")
            self.assertEqual(seen["year"], "2001")
            self.assertEqual(r.get_json()["candidates"][0]["id"], "99")
        finally:
            web.engine.search_candidates = old_search
            web.engine.all_results = old_results


if __name__ == "__main__":
    unittest.main(verbosity=2)
