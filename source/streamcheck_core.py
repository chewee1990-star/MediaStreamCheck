"""StreamCheck core scanning engine (extracted from the former desktop app).

This module contains only the non-UI logic the web application needs:
filename parsing, TMDb search/provider lookup, per-file processing, row
building, duplicate marking and server (Plex/Jellyfin) collection.  There is
no Tkinter/desktop code here any more; ``StreamCheckWeb.py`` is the UI.
"""

import difflib
import json
import os
import queue
import re
import threading
import time
from datetime import datetime

import requests


VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".wmv"}


CONFIG_DIR = os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"), "MediaStreamChecker"
)


CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")


CACHE_PATH = os.path.join(CONFIG_DIR, "scan_cache.json")


CACHE_VERSION = 5  # bump when cached row fields change


ALL_SERVICES = "All services"


ALL_TYPES = "All"


POSTER_BASE_URL = "https://image.tmdb.org/t/p/w185"


DEFAULT_EXCLUSIONS = "Extras, Sample, Featurette, Trailer, Behind the Scenes"


SEARCH_PLACEHOLDER = "Search titles, files, providers…"


GENRE_NAMES = {
    12: "Adventure", 14: "Fantasy", 16: "Animation", 18: "Drama",
    27: "Horror", 28: "Action", 35: "Comedy", 36: "History",
    37: "Western", 53: "Thriller", 80: "Crime", 99: "Documentary",
    878: "Science Fiction", 9648: "Mystery", 10402: "Music",
    10749: "Romance", 10751: "Family", 10752: "War", 10759: "Action & Adventure",
    10762: "Kids", 10763: "News", 10764: "Reality", 10765: "Sci-Fi & Fantasy",
    10766: "Soap", 10767: "Talk", 10768: "War & Politics", 10770: "TV Movie",
}


JUSTWATCH_CODES = {
    "netflix": "nfx",
    "amazon prime video": "amp",
    "prime video": "amp",
    "amazon video": "amp",
    "disney plus": "dnp",
    "disney+": "dnp",
    "apple tv+": "atv",
    "apple tv plus": "atv",
    "max": "hbm",
    "hbo max": "hbm",
    "hulu": "hlu",
    "bbc iplayer": "bbc",
    "itv hub": "itv",
    "itvx": "itv",
    "channel 4": "ch4",
    "all 4": "ch4",
    "sky go": "skg",
    "sky store": "sks",
    "now": "now",
    "now tv": "now",
    "apple tv": "atp",
    "itunes": "atp",
    "google play": "gpl",
    "microsoft store": "mcs",
    "paramount plus": "pmp",
    "peacock": "pec",
    "crunchyroll": "cru",
    "funimation": "fun",
    "rakuten tv": "rkt",
    "discovery plus": "dsc",
    "mubi": "mub",
    "freevee": "afv",
    "amazon freevee": "afv",
    "tubi": "tub",
    "pluto tv": "plu",
    "youtube premium": "ytp",
    "stan": "stn",
    "binge": "bng",
    "foxtel now": "fox",
}


JUSTWATCH_REGIONS = {"GB": "uk", "UK": "uk"}


RESOLUTION_PATTERNS = (
    (r"\b(2160p|4k|uhd)\b", "4K"),
    (r"\b1080p\b", "1080p"),
    (r"\b720p\b", "720p"),
    (r"\b480p\b", "480p"),
)


CODEC_PATTERNS = (
    (r"\bhevc\b|\bx265\b|\bh\.265\b", "HEVC"),
    (r"\bh264\b|\bx264\b|\bh\.264\b|\bavc\b", "H.264"),
    (r"\bav1\b", "AV1"),
    (r"\bvp9\b", "VP9"),
    (r"\bdivx\b", "DivX"),
    (r"\bxvid\b", "XviD"),
)


_ILLEGAL_XLSX_CHARS = re.compile(r"[\000-\010]|[\013-\014]|[\016-\037]")


def _as_bool(value, default=False):
    if value is None:
        return default
    return str(value).lower() not in ("false", "0", "no", "")


def _atomic_write_json(path, data, *, indent=None):
    """Write JSON atomically so a crash never leaves a truncated file.

    The temp file is unique per caller (pid + thread) and os.replace is
    retried briefly: on Windows, concurrent writers sharing one .tmp path
    (or a reader/antivirus holding the target) otherwise fail with
    WinError 5/32.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(temp_path, "w", encoding="utf-8") as output:
            json.dump(
                data,
                output,
                indent=indent,
                ensure_ascii=False,
                separators=(",", ":") if indent is None else None,
            )
        for attempt in range(8):
            try:
                os.replace(temp_path, path)
                break
            except OSError:
                if attempt == 7:
                    raise
                time.sleep(0.02 * (attempt + 1) + 0.005 * (attempt % 3))
    except (OSError, TypeError, ValueError):
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise


def _slugify(text):
    text = re.sub(r"\(\d{4}\)", "", text or "")
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return text or "title"


PROVIDER_ALIASES = {
    "amazon prime video": "Prime Video",
    "prime video": "Prime Video",
    "amazon video": "Prime Video",
    "amazon": "Prime Video",
    "disney plus": "Disney+",
    "disney+": "Disney+",
    "hbo max": "Max",
    "max": "Max",
    "apple tv plus": "Apple TV+",
    "apple tv+": "Apple TV+",
    "apple tv": "Apple TV",
    "itunes": "Apple TV",
    "paramount plus": "Paramount+",
    "paramount+": "Paramount+",
    "channel 4": "Channel 4",
    "all 4": "Channel 4",
    "itv hub": "ITVX",
    "itvx": "ITVX",
    "now tv": "NOW",
    "now": "NOW",
    "google play": "Google Play",
    "microsoft store": "Microsoft Store",
    "funimation": "Crunchyroll",
    "discovery plus": "Discovery+",
    "discovery+": "Discovery+",
}


def _normalise_provider_name(name):
    if not name:
        return name
    return PROVIDER_ALIASES.get(name.strip().lower(), name.strip())


def _parse_media_tech(filename):
    lowered = filename.lower()
    resolution = ""
    for pattern, label in RESOLUTION_PATTERNS:
        if re.search(pattern, lowered):
            resolution = label
            break
    codec = ""
    for pattern, label in CODEC_PATTERNS:
        if re.search(pattern, lowered):
            codec = label
            break
    return resolution, codec


def _parse_episode_info(filename):
    """Return (season, [episode numbers]) parsed from a filename, or (None, [])."""
    name = os.path.splitext(os.path.basename(filename))[0]
    # S01E02, S01E02-E03, S01E02+03, S01E02~03, S1E2
    match = re.search(r"[sS](\d{1,2})[eE](\d{1,3})(?:\s*[-+&~]+\s*[eE]?(\d{1,3}))?", name)
    if match:
        season = int(match.group(1))
        start = int(match.group(2))
        end = int(match.group(3)) if match.group(3) else start
        episodes = list(range(start, end + 1))
        return season, episodes
    # 1x02, 1x02+03
    match = re.search(r"\b(\d{1,2})[xX](\d{1,3})(?:\s*[-+&~]+\s*(\d{1,3}))?", name)
    if match:
        season = int(match.group(1))
        start = int(match.group(2))
        end = int(match.group(3)) if match.group(3) else start
        episodes = list(range(start, end + 1))
        return season, episodes
    return None, []


class Engine:
    """Headless scanning engine.  No widgets: UI callbacks are no-ops here
    (the web layer overrides ``_on_ui`` to route log/progress events)."""

    def __init__(self, config=None):
        self.cache_lock = threading.Lock()
        self._thread_local = threading.local()
        self.search_cache = {}
        self.provider_cache = {}
        self.detail_cache = {}
        self.server_item_ids = {}
        self.server_watched = {}
        self.server_guids = {}
        self.scan_cache = {}
        self.cancel_event = threading.Event()
        self._ui_queue = queue.Queue()
        self._closing = False
        self.auth_error_shown = False
        self.enrich_details = True
        self.all_results = []
        self.config = config or {}
        self.server_config = dict(self.config.get("server", {}))

    # --- UI callbacks (no-ops headless; the web adapter replaces _on_ui) ---
    def _log_error(self, *args):
        pass

    def _set_progress(self, *args):
        pass

    def _note_cached(self, *args):
        pass

    def _show_error(self, *args):
        pass

    def notify_user(self, *args):
        pass

    def _poll_ui_queue(self):
        pass

    def exclusion_keywords(self):
        return []

    def is_excluded(self, path, keywords=None):
        lowered = path.lower()
        words = keywords if keywords is not None else self.exclusion_keywords()
        return any(keyword in lowered for keyword in words)

    def _session(self):
        """One requests.Session per worker thread (connections are reused)."""
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = requests.Session()
            self._thread_local.session = session
        return session

    def _request_with_retry(self, url, params=None, headers=None):
        import random

        response = None
        for attempt in range(4):
            try:
                response = self._session().get(
                    url, params=params, headers=headers, timeout=15
                )
                status = response.status_code
                if status == 429 or 500 <= status < 600:
                    if attempt < 3:
                        # Exponential backoff with full jitter; honour Retry-After.
                        retry_after = response.headers.get("Retry-After")
                        try:
                            base = float(retry_after) if retry_after else 2**attempt
                        except (TypeError, ValueError):
                            base = 2**attempt
                        delay = random.uniform(base * 0.5, base * 1.5)
                        self._on_ui(
                            self._log_error,
                            f"Server returned {status}; retrying in {delay:.1f}s ({url})",
                        )
                        if self.cancel_event.wait(delay):
                            break
                        continue
                return response
            except requests.RequestException:
                if attempt == 3:
                    raise
                delay = random.uniform(2**attempt * 0.5, 2**attempt * 1.5)
                if self.cancel_event.wait(delay):
                    break
        if response is None:
            raise requests.RequestException("Request cancelled")
        return response

    def collect_plex_files(self, keywords=None):
        self.server_item_ids = getattr(self, "server_item_ids", {})
        self.server_watched = getattr(self, "server_watched", {})
        self.server_guids = getattr(self, "server_guids", {})
        base = self.server_config.get("plex_url", "").rstrip("/")
        token = self.server_config.get("plex_token", "").strip()
        if not base or not token:
            raise ValueError("Set the Plex URL and token in Server settings.")
        headers = {"X-Plex-Token": token, "Accept": "application/json"}
        response = self._request_with_retry(
            f"{base}/library/sections", headers=headers
        )
        response.raise_for_status()
        directories = (
            response.json().get("MediaContainer", {}).get("Directory", [])
        )
        wanted = self.server_config.get("plex_section", "").strip().lower()
        files = []
        for section in directories:
            title = section.get("title", "")
            if wanted and wanted not in title.lower():
                continue
            key = section.get("key")
            if not key:
                continue
            response = self._request_with_retry(
                f"{base}/library/sections/{key}/all", headers=headers
            )
            response.raise_for_status()
            items = response.json().get("MediaContainer", {}).get("Metadata", [])
            for item in items:
                rating_key = item.get("ratingKey")
                watched = int(item.get("viewCount", 0) or 0) > 0
                for media in item.get("Media", []):
                    for part in media.get("Part", []):
                        path = part.get("file")
                        if (
                            path
                            and os.path.splitext(path)[1].lower() in VIDEO_EXTENSIONS
                            and not self.is_excluded(path, keywords)
                        ):
                            files.append(path)
                            if rating_key:
                                self.server_item_ids[path] = str(rating_key)
                                self.server_watched[path] = watched
                            guids = {}
                            for guid in item.get("Guid", []):
                                identifier = guid.get("id", "")
                                if identifier.startswith("tmdb://"):
                                    guids["tmdb"] = identifier.split("://", 1)[1]
                                elif identifier.startswith("imdb://"):
                                    guids["imdb"] = identifier.split("://", 1)[1]
                                elif identifier.startswith("tvdb://"):
                                    guids["tvdb"] = identifier.split("://", 1)[1]
                            if guids:
                                self.server_guids[path] = guids
        return sorted(set(files))

    def collect_jellyfin_files(self, keywords=None):
        self.server_item_ids = getattr(self, "server_item_ids", {})
        self.server_watched = getattr(self, "server_watched", {})
        self.server_guids = getattr(self, "server_guids", {})
        base = self.server_config.get("jellyfin_url", "").rstrip("/")
        token = self.server_config.get("jellyfin_token", "").strip()
        if not base or not token:
            raise ValueError("Set the Jellyfin URL and API key in Server settings.")
        params = {
            "api_key": token,
            "Recursive": "true",
            "Fields": "Path,UserData",
        }
        response = self._request_with_retry(f"{base}/Items", params=params)
        response.raise_for_status()
        files = []
        for item in response.json().get("Items", []):
            path = item.get("Path")
            if (
                path
                and os.path.splitext(path)[1].lower() in VIDEO_EXTENSIONS
                and not self.is_excluded(path, keywords)
            ):
                files.append(path)
                item_id = item.get("Id")
                if item_id:
                    self.server_item_ids[path] = str(item_id)
                user_data = item.get("UserData") or {}
                self.server_watched[path] = bool(user_data.get("Played"))
                provider_ids = item.get("ProviderIds") or {}
                guids = {}
                for key, value in provider_ids.items():
                    lowered = key.lower()
                    if lowered in ("tmdb", "imdb", "tvdb") and value:
                        guids[lowered] = str(value)
                if guids:
                    self.server_guids[path] = guids
        return sorted(set(files))

    @staticmethod
    def _file_signature(filepath):
        try:
            stat_result = os.stat(filepath)
            return f"{stat_result.st_size}:{stat_result.st_mtime_ns}"
        except OSError:
            return None

    def clean_media_filename(self, filename):
        name, _ = os.path.splitext(filename)
        # Leading release-group tags are common in anime releases.
        name = re.sub(r"^\[[^\]]+\]\s*", "", name)

        year_match = re.search(r"\b(19\d{2}|20\d{2})\b", name)
        year = year_match.group(1) if year_match else None

        # S01E01, S01E01-E02, 1x01+02, etc.
        tv_match = re.search(
            r"(.+?)[sS]\d{2}[eE]\d{2}(?:\s*[-+&~]+\s*[eE]?\d{2})*", name
        )
        if not tv_match:
            tv_match = re.search(
                r"(.+?)\d{1,2}[xX]\d{2}(?:\s*[-+&~]+\s*\d{2})*", name
            )
        if not tv_match:
            # Anime absolute numbering: "Show Name - 12 [1080p]" or "Show.Name.-.12.[1080p]"
            tv_match = re.search(
                r"(.+?)[._\s]*-[._\s]*\d{2,3}(?=[._\s\[(]|$)", name
            )

        if tv_match:
            title = tv_match.group(1)
            media_type = "tv"
            without_year = re.sub(r"\b(?:19|20)\d{2}\b", " ", title)
            if without_year.strip(" ._-"):
                title = without_year
        else:
            media_type = "movie"
            title = re.split(
                r"\b(?:19|20)\d{2}\b|1080p|720p|2160p|UHD|BluRay|BRRip|WEB-DL|WEBRip|HDRip|x264|x265|HDTV|"
                r"Criterion\.?Collection|Directors?\s?Cut|Extended\.?Edition|Remastered|"
                r"\d+(?:st|nd|rd|th)\s+Anniversary|EXTENDED|PROPER|REPACK",
                name,
                flags=re.IGNORECASE,
            )[0]

        clean_title = re.sub(r"[._]+", " ", title)
        clean_title = re.sub(r"\s+", " ", clean_title).strip(" -[]()")
        return clean_title, media_type, year

    def validate_api_key(self, api_key):
        response = self._request_with_retry(
            "https://api.themoviedb.org/3/configuration",
            params={"api_key": api_key},
        )
        return response.status_code == 200

    def _read_nfo_hint(self, filepath):
        """Look for a Kodi/Jellyfin .nfo next to the file or in its folder."""
        candidates = []
        folder = os.path.dirname(filepath)
        base = os.path.splitext(os.path.basename(filepath))[0]
        candidates.append(os.path.join(folder, base + ".nfo"))
        candidates.append(os.path.join(folder, "movie.nfo"))
        candidates.append(os.path.join(folder, "tvshow.nfo"))
        for nfo_path in candidates:
            if not os.path.isfile(nfo_path):
                continue
            try:
                import xml.etree.ElementTree as ET

                tree = ET.parse(nfo_path)
                root = tree.getroot()
            except (OSError, ET.ParseError):
                continue
            tmdb_id = None
            for tag in ("tmdbid", "tmdb", "id"):
                node = root.find(tag)
                if node is not None and node.text and node.text.strip().isdigit():
                    tmdb_id = int(node.text.strip())
                    break
            if tmdb_id is None:
                for node in root.findall("uniqueid"):
                    if (node.get("type", "").lower() == "tmdb"
                            and node.text and node.text.strip().isdigit()):
                        tmdb_id = int(node.text.strip())
                        break
            title = (root.findtext("title") or "").strip()
            year_text = (root.findtext("year") or "").strip()
            year = year_text if year_text.isdigit() else None
            if tmdb_id or title:
                return {"tmdb_id": tmdb_id, "title": title, "year": year}
        hint_match = re.search(r"\{?tmdb[-_ ]?(\d+)\}?", filepath, re.IGNORECASE)
        if hint_match:
            return {"tmdb_id": int(hint_match.group(1)), "title": "", "year": None}
        return None

    def _fetch_tmdb_by_id(self, api_key, media_type, tmdb_id):
        try:
            url = f"https://api.themoviedb.org/3/{media_type}/{tmdb_id}"
            response = self._request_with_retry(url, params={"api_key": api_key})
            response.raise_for_status()
            result = response.json()
            result.setdefault("title", result.get("name") or result.get("title"))
            result.setdefault("release_date", result.get("first_air_date"))
            if "genre_ids" not in result and "genres" in result:
                result["genre_ids"] = [
                    g.get("id") for g in result["genres"] if g.get("id")
                ]
            match = self._match_from_result(result)
            match["confidence"] = 100
            return match
        except (requests.RequestException, ValueError):
            return None

    def search_tmdb(self, api_key, title, media_type, year=None, filepath=None):
        hint = self._read_nfo_hint(filepath) if filepath else None
        if hint and hint.get("tmdb_id"):
            match = self._fetch_tmdb_by_id(api_key, media_type, hint["tmdb_id"])
            if match:
                return match
        if hint and hint.get("title"):
            title = hint["title"]
            year = hint.get("year") or year

        url = f"https://api.themoviedb.org/3/search/{media_type}"
        params = {"api_key": api_key, "query": title, "include_adult": "false"}
        if year and media_type == "movie":
            params["year"] = year

        response = self._request_with_retry(url, params=params)
        response.raise_for_status()
        results = response.json().get("results", [])

        # A wrong year in a filename shouldn't hide an otherwise good match.
        if not results and year and media_type == "movie":
            params.pop("year", None)
            response = self._request_with_retry(url, params=params)
            response.raise_for_status()
            results = response.json().get("results", [])

        if not results:
            return None
        candidates = [self._match_from_result(item, title) for item in results[:5]]
        for candidate in candidates:
            ratio = difflib.SequenceMatcher(
                None,
                re.sub(r"[^a-z0-9 ]", "", (title or "").lower()),
                re.sub(r"[^a-z0-9 ]", "", (candidate.get("title") or "").lower()),
            ).ratio()
            if year and candidate.get("year") == year:
                ratio += 0.15
            candidate["confidence"] = min(round(ratio * 100), 100)
        candidates.sort(key=lambda c: c.get("confidence", 0), reverse=True)
        best = candidates[0]
        if best.get("confidence", 0) < 70:
            best["needs_review"] = True
        return best

    @staticmethod
    def _match_from_result(result, fallback_title=""):
        release_date = result.get("release_date") or result.get("first_air_date") or ""
        genre_ids = result.get("genre_ids") or []
        return {
            "id": result.get("id"),
            "title": result.get("title") or result.get("name") or fallback_title,
            "year": release_date[:4],
            "overview": result.get("overview", ""),
            "poster_path": result.get("poster_path", ""),
            "vote_average": result.get("vote_average", 0),
            "genre_ids": genre_ids,
            "genres": [
                GENRE_NAMES[item] for item in genre_ids if item in GENRE_NAMES
            ],
        }

    def search_candidates(self, api_key, title, media_type, year=None, limit=5):
        url = f"https://api.themoviedb.org/3/search/{media_type}"
        params = {
            "api_key": api_key,
            "query": title,
            "include_adult": "false",
        }
        if year and media_type == "movie":
            params["year"] = year
        response = self._request_with_retry(url, params=params)
        response.raise_for_status()
        results = response.json().get("results", [])[:limit]
        candidates = [self._match_from_result(item, title) for item in results]
        for candidate in candidates:
            ratio = difflib.SequenceMatcher(
                None,
                re.sub(r"[^a-z0-9 ]", "", title.lower()),
                re.sub(r"[^a-z0-9 ]", "", candidate["title"].lower()),
            ).ratio()
            if year and candidate["year"] == year:
                ratio += 0.15
            candidate["confidence"] = min(round(ratio * 100), 100)
        return candidates

    @staticmethod
    def _service_links(title, media_type, region, names):
        """Build per-service JustWatch deep links for providers we know."""
        links = {}
        kind = "tv-series" if media_type == "tv" else "movie"
        slug = _slugify(title)
        region_code = (region or "us").upper()
        region_path = JUSTWATCH_REGIONS.get(region_code, region_code.lower())
        for name in names:
            code = JUSTWATCH_CODES.get(name.lower())
            if code:
                links[name] = (
                    f"https://www.justwatch.com/{region_path}/{kind}/{slug}"
                    f"?providers={code}"
                )
        return links

    def _refresh_service_links(self, row):
        """Recompute deep links for cached rows (e.g. after a link-format fix)."""
        row["service_links"] = self._service_links(
            row.get("matched") or row.get("title", ""),
            "tv" if row.get("type") == "TV" else "movie",
            row.get("region", ""),
            row.get("streaming_names", []),
        )
        return row

    def get_watch_providers(self, api_key, media_type, tmdb_id, region):
        url = f"https://api.themoviedb.org/3/{media_type}/{tmdb_id}/watch/providers"
        response = self._request_with_retry(url, params={"api_key": api_key})
        response.raise_for_status()

        regional = response.json().get("results", {}).get(region.upper(), {})
        availability_url = regional.get("link", "")
        descriptions = []
        all_names = set()
        streaming_names = set()
        rent_buy_names = set()
        streaming = False
        categories = (
            ("flatrate", "Subscription", True),
            ("free", "Free", True),
            ("ads", "Free with ads", True),
            ("rent", "Rent", False),
            ("buy", "Buy", False),
        )
        for key, label, counts_as_streaming in categories:
            names = [
                _normalise_provider_name(provider.get("provider_name", ""))
                for provider in regional.get(key, [])
                if provider.get("provider_name")
            ]
            if names:
                unique_names = list(dict.fromkeys(names))
                all_names.update(unique_names)
                descriptions.append(f"{label}: {', '.join(unique_names)}")
                if counts_as_streaming:
                    streaming = True
                    streaming_names.update(unique_names)
                else:
                    rent_buy_names.update(unique_names)

        if not descriptions:
            return {
                "description": "Not available in this region",
                "streaming": False,
                "names": [],
                "streaming_names": [],
                "rent_buy_names": [],
                "url": availability_url,
                "region": region,
            }
        return {
            "description": "; ".join(descriptions),
            "streaming": streaming,
            "names": sorted(all_names),
            "streaming_names": sorted(streaming_names),
            "rent_buy_names": sorted(rent_buy_names),
            "url": availability_url,
            "region": region,
        }

    def get_title_details(self, api_key, media_type, tmdb_id, region="GB"):
        """Fetch runtime, certification, director, trailer and collection."""
        key = (media_type, tmdb_id)
        with self.cache_lock:
            cached = self.detail_cache.get(key)
        if cached is not None:
            return cached
        details = {
            "runtime": 0, "certification": "", "director": "",
            "trailer_key": "", "collection": "", "collection_id": None,
        }
        try:
            url = f"https://api.themoviedb.org/3/{media_type}/{tmdb_id}"
            params = {
                "api_key": api_key,
                "append_to_response": "release_dates,content_ratings,credits,videos",
            }
            response = self._request_with_retry(url, params=params)
            response.raise_for_status()
            data = response.json()
            if media_type == "movie":
                details["runtime"] = data.get("runtime") or 0
            else:
                runtimes = data.get("episode_run_time") or []
                details["runtime"] = runtimes[0] if runtimes else 0
            # certification
            cert = ""
            if media_type == "movie":
                for country in (data.get("release_dates", {}) or {}).get("results", []):
                    if country.get("iso_3166_1") == (region or "GB").upper():
                        releases = country.get("release_dates", [])
                        for rel in releases:
                            if rel.get("certification"):
                                cert = rel["certification"]
                                break
                        if cert:
                            break
                if not cert:
                    for country in (data.get("release_dates", {}) or {}).get("results", []):
                        releases = country.get("release_dates", [])
                        for rel in releases:
                            if rel.get("certification"):
                                cert = rel["certification"]
                                break
                        if cert:
                            break
            else:
                for country in (data.get("content_ratings", {}) or {}).get("results", []):
                    if country.get("iso_3166_1") == (region or "GB").upper():
                        cert = country.get("rating", "")
                        break
                if not cert:
                    ratings = (data.get("content_ratings", {}) or {}).get("results", [])
                    if ratings:
                        cert = ratings[0].get("rating", "")
            details["certification"] = cert
            for crew in (data.get("credits", {}) or {}).get("crew", []):
                if crew.get("job") == "Director":
                    details["director"] = crew.get("name", "")
                    break
            for video in (data.get("videos", {}) or {}).get("results", []):
                if (video.get("site") == "YouTube"
                        and video.get("type") == "Trailer"):
                    details["trailer_key"] = video.get("key", "")
                    break
            collection = data.get("belongs_to_collection")
            if isinstance(collection, dict):
                details["collection"] = collection.get("name", "")
                details["collection_id"] = collection.get("id")
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pass
        with self.cache_lock:
            self.detail_cache[key] = details
        return details

    def _on_ui(self, func, *args):
        """Queue a callback for the Tk main thread (safe from any worker)."""
        if not self._closing:
            self._ui_queue.put((func, args))

    def _mark_duplicates(self, rows=None):
        rows = self.all_results if rows is None else rows
        # Union-find grouping: rows are duplicates when they share a TMDb ID
        # OR the same matched title + year (catches mismatched/missing IDs).
        # TV episodes are distinguished by season/episode so a whole series
        # is not grouped as duplicates.
        parent = list(range(len(rows)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        by_id, by_title = {}, {}
        for i, row in enumerate(rows):
            ep_sig = ""
            if row.get("type") == "TV":
                eps = ",".join(str(e) for e in (row.get("episodes") or []))
                ep_sig = f"|{row.get('season')}|{eps}"
            tid = row.get("tmdb_id")
            if tid:
                key = (str(tid), row.get("type"), ep_sig)
                if key in by_id:
                    union(i, by_id[key])
                else:
                    by_id[key] = i
            title_key = (
                re.sub(r"[^a-z0-9]+", " ",
                       (row.get("matched") or row.get("title") or "").lower()).strip(),
                str(row.get("year") or ""), row.get("type"), ep_sig,
            )
            if title_key[0]:
                if title_key in by_title:
                    union(i, by_title[title_key])
                else:
                    by_title[title_key] = i
        groups = {}
        for i, row in enumerate(rows):
            groups.setdefault(find(i), []).append(row)
        for group_rows in groups.values():
            is_dup = len(group_rows) > 1
            for row in group_rows:
                row["duplicate"] = is_dup
                row["duplicate_count"] = len(group_rows)
                row["duplicate_group_size"] = len(group_rows)
            if is_dup:
                def _score(item):
                    rank = {"4K": 4, "1080p": 3, "720p": 2, "480p": 1}.get(
                        item.get("resolution", ""), 0
                    )
                    return (rank, item.get("file_size", 0) or 0)
                best = max(group_rows, key=_score)
                for row in group_rows:
                    row["duplicate_best"] = row is best
            else:
                for row in group_rows:
                    row["duplicate_best"] = True

    @staticmethod
    def _empty_provider_info(description="", region=""):
        return {
            "description": description,
            "streaming": False,
            "names": [],
            "streaming_names": [],
            "rent_buy_names": [],
            "url": "",
            "region": region,
        }

    def _make_row(
        self,
        filepath,
        title,
        media_type,
        match,
        provider_info,
        cached=False,
        first_seen=None,
        previous_names=None,
        region=None,
        season=None,
        episodes=None,
        confidence=None,
        needs_review=False,
        runtime=None,
        certification="",
        director="",
        trailer_key="",
        collection="",
        collection_id=None,
        tmdb_id=None,
        watched=False,
        play_count=0,
        last_watched="",
        server_item_id="",
        server_type="",
    ):
        matched = ""
        if match:
            matched = match.get("title") or ""
            if match.get("year"):
                matched += f" ({match['year']})"

        effective_region = region or provider_info.get("region", "") or "GB"
        resolution, codec = _parse_media_tech(os.path.basename(filepath))
        match_data = match or {}
        service_names = [
            _normalise_provider_name(name)
            for name in (provider_info.get("streaming_names", []) or provider_info.get("names", []))
        ]
        service_names = list(dict.fromkeys(service_names))
        service_links = self._service_links(
            match_data.get("title") or title, media_type, effective_region, service_names
        )

        try:
            file_size = os.path.getsize(filepath)
        except OSError:
            file_size = 0
        season_val, episodes_val = _parse_episode_info(filepath)
        if season is None:
            season = season_val
        if not episodes:
            episodes = episodes_val
        if tmdb_id is None and match:
            tmdb_id = match.get("id")
        if confidence is None:
            confidence = match.get("confidence", 100) if match else 0
        if runtime is None:
            runtime = match.get("runtime", 0) if match else 0
        if not certification:
            certification = match.get("certification", "") if match else ""
        if not director:
            director = match.get("director", "") if match else ""
        if not trailer_key:
            trailer_key = match.get("trailer_key", "") if match else ""
        if not collection:
            collection = match.get("collection", "") if match else ""
        if collection_id is None and match:
            collection_id = match.get("collection_id")

        now = datetime.now().isoformat(timespec="seconds")
        first_seen = first_seen or now
        names = set(provider_info["names"])
        previous = set(previous_names or [])
        added = sorted(names - previous)
        removed = sorted(previous - names)
        if not cached and previous_names is None:
            change, is_new = "New this scan", True
        else:
            parts = []
            if added:
                parts.append("Added: " + ", ".join(added))
            if removed:
                parts.append("Lost: " + ", ".join(removed))
            change, is_new = "; ".join(parts), False

        normalised_names = sorted({
            _normalise_provider_name(name) for name in provider_info.get("names", [])
        })
        normalised_streaming = sorted({
            _normalise_provider_name(name)
            for name in provider_info.get("streaming_names", [])
        })
        normalised_rent_buy = sorted({
            _normalise_provider_name(name)
            for name in provider_info.get("rent_buy_names", [])
        })
        return {
            "filepath": filepath,
            "title": title or os.path.basename(filepath),
            "matched": matched,
            "type": "TV" if media_type == "tv" else "Film",
            "providers": provider_info["description"],
            "provider_names": normalised_names,
            "streaming_names": normalised_streaming,
            "rent_buy_names": normalised_rent_buy,
            "on_streaming": provider_info["streaming"],
            "url": provider_info.get("url", ""),
            "service_links": service_links,
            "region": effective_region,
            "overview": match_data.get("overview", ""),
            "poster_path": match_data.get("poster_path", ""),
            "year": match_data.get("year", ""),
            "rating": match_data.get("vote_average", 0) or 0,
            "genres": match_data.get("genres", []),
            "resolution": resolution,
            "codec": codec,
            "season": season,
            "episodes": episodes or [],
            "tmdb_id": tmdb_id,
            "match_confidence": confidence or 0,
            "needs_review": bool(needs_review),
            "runtime": runtime or 0,
            "certification": certification or "",
            "director": director or "",
            "trailer_key": trailer_key or "",
            "collection": collection or "",
            "collection_id": collection_id,
            "file_size": file_size,
            "watched": bool(watched),
            "play_count": play_count or 0,
            "last_watched": last_watched or "",
            "server_item_id": server_item_id or "",
            "server_type": server_type or "",
            "first_seen": first_seen,
            "last_seen": now,
            "change": change,
            "is_new": is_new,
            "cached": cached,
        }

    @staticmethod
    def _normalise_cached_row(row, filepath, title, media_type, region):
        """Fill in fields that older or partially written caches may lack."""
        defaults = {
            "filepath": filepath,
            "title": title or os.path.basename(filepath),
            "matched": "",
            "type": "TV" if media_type == "tv" else "Film",
            "providers": "",
            "provider_names": [],
            "streaming_names": [],
            "rent_buy_names": [],
            "on_streaming": False,
            "url": "",
            "service_links": {},
            "region": region,
            "overview": "",
            "poster_path": "",
            "year": "",
            "rating": 0,
            "genres": [],
            "resolution": "",
            "codec": "",
            "season": None,
            "episodes": [],
            "tmdb_id": None,
            "match_confidence": 0,
            "needs_review": False,
            "runtime": 0,
            "certification": "",
            "director": "",
            "trailer_key": "",
            "collection": "",
            "file_size": 0,
            "watched": False,
            "play_count": 0,
            "last_watched": "",
            "server_item_id": "",
            "server_type": "",
            "first_seen": "",
            "last_seen": "",
            "change": "",
            "is_new": False,
        }
        for key, value in defaults.items():
            row.setdefault(key, value)
        for key in ("provider_names", "streaming_names", "rent_buy_names", "genres"):
            if not isinstance(row.get(key), list):
                row[key] = []
        if not isinstance(row.get("service_links"), dict):
            row["service_links"] = {}
        return row

    @staticmethod
    def _cacheable(row):
        providers = row.get("providers", "")
        if providers in ("", "Searching...", "Network error", "No TMDb match found"):
            return False
        # Transient TMDb failures should be retried on the next scan.
        return not providers.startswith("TMDb error")

    def _cached_provider(self, api_key, media_type, tmdb_id, region, filename=""):
        """Thread-safe provider lookup with a shared cache keyed by region."""
        key = (media_type, tmdb_id, region)
        with self.cache_lock:
            cached = self.provider_cache.get(key)
        if cached is not None:
            return cached
        try:
            info = self.get_watch_providers(api_key, media_type, tmdb_id, region)
        except requests.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else "?"
            info = self._empty_provider_info(f"TMDb error ({code})", region)
            self._on_ui(self._log_error, f"{filename}: TMDb error {code}")
        except requests.RequestException as exc:
            info = self._empty_provider_info("Network error", region)
            self._on_ui(self._log_error, f"{filename}: network error ({exc})")
        with self.cache_lock:
            self.provider_cache[key] = info
        return info

    def _process_file(self, filepath, index, total, api_key, region, offline, source="Folder"):
        """Process a single file; returns a row dict (or None when cancelled)."""
        if self.cancel_event.is_set():
            return None

        filename = os.path.basename(filepath)
        signature = self._file_signature(filepath)
        title, media_type, year = self.clean_media_filename(filename)
        with self.cache_lock:
            entry = self.scan_cache.get(filepath)
        reusable = (
            not offline
            and entry is not None
            and signature is not None
            and entry.get("version") == CACHE_VERSION
            and entry.get("signature") == signature
        )

        row = None
        match = None
        providers_by_region = {}

        if offline:
            previous_row = entry.get("row", {}) if entry else {}
            if previous_row:
                row = self._normalise_cached_row(
                    dict(previous_row), filepath, title, media_type, region
                )
                row.update({
                    "cached": True,
                    "is_new": False,
                    "change": previous_row.get("change", ""),
                })
                self._refresh_service_links(row)
                match = entry.get("match")
                providers_by_region = dict(entry.get("providers_by_region", {}))
                self._on_ui(self._note_cached)
            else:
                row = self._make_row(
                    filepath, title, media_type, None,
                    self._empty_provider_info("Not cached (offline)", region),
                    region=region,
                )
                row["change"] = ""
                row["is_new"] = False
            self._on_ui(self._set_progress, index, total, filename, True)
            return row

        if reusable:
            match = entry.get("match")
            providers_by_region = dict(entry.get("providers_by_region", {}))
            previous_row = entry.get("row", {})
            if match and match.get("id"):
                # Cached matches already carry enriched fields from the scan
                # that stored them; only fetch details when they are absent.
                if self.enrich_details and "runtime" not in match:
                    details = self.get_title_details(
                        api_key, media_type, match["id"], region
                    )
                    match = dict(match)
                    match.update(details)
                    with self.cache_lock:
                        if filepath in self.scan_cache:
                            self.scan_cache[filepath]["match"] = match
                self._on_ui(self._set_progress, index, total, filename, True)
                provider_info = self._cached_provider(
                    api_key, media_type, match["id"], region, filename
                )
                providers_by_region[region] = provider_info
                row = self._make_row(
                    filepath, title, media_type, match, provider_info,
                    cached=True,
                    first_seen=previous_row.get("first_seen"),
                    previous_names=previous_row.get("provider_names"),
                    region=region,
                    confidence=match.get("confidence") if match else 0,
                    needs_review=bool(match and match.get("needs_review")),
                    tmdb_id=match.get("id") if match else None,
                )
                self._on_ui(self._note_cached)
        else:
            self._on_ui(self._set_progress, index, total, filename, False)

        if row is None:
            row = self._make_row(
                filepath, title, media_type, None,
                self._empty_provider_info(region=region), region=region,
            )
            row["change"] = ""
            row["is_new"] = False
            try:
                search_key = (title.lower(), media_type, year)
                with self.cache_lock:
                    match_cached = search_key in self.search_cache
                    match = self.search_cache.get(search_key)
                if not match_cached:
                    match = self.search_tmdb(
                        api_key, title, media_type,
                        year if media_type == "movie" else None,
                        filepath=filepath,
                    )
                    with self.cache_lock:
                        self.search_cache[search_key] = match

                if not match or not match.get("id"):
                    row["providers"] = "No TMDb match found"
                    self._on_ui(
                        self._log_error,
                        f"No TMDb match for '{title}' ({filename})",
                    )
                else:
                    if self.enrich_details:
                        details = self.get_title_details(
                            api_key, media_type, match["id"], region
                        )
                        match = dict(match)
                        match.update(details)
                    provider_info = self._cached_provider(
                        api_key, media_type, match["id"], region, filename
                    )
                    providers_by_region = {region: provider_info}
                    row = self._make_row(
                        filepath, title, media_type, match, provider_info, region=region,
                        confidence=match.get("confidence") if match else 0,
                        needs_review=bool(match and match.get("needs_review")),
                        tmdb_id=match.get("id") if match else None,
                    )
            except requests.HTTPError as exc:
                status_code = (
                    exc.response.status_code if exc.response is not None else "?"
                )
                row["providers"] = f"TMDb error ({status_code})"
                self._on_ui(self._log_error, f"{filename}: TMDb error {status_code}")
                if str(status_code) == "401":
                    with self.cache_lock:
                        first_auth_error = not self.auth_error_shown
                        self.auth_error_shown = True
                    if first_auth_error:
                        self._on_ui(
                            self._show_error, "Invalid API key",
                            "TMDb rejected the API key. Scan stopped.",
                        )
                        self.cancel_event.set()
            except requests.RequestException as exc:
                row["providers"] = "Network error"
                self._on_ui(self._log_error, f"{filename}: network error ({exc})")

        if row.get("change", "").startswith("Added:"):
            self._on_ui(
                self.notify_user, "New streaming availability",
                f"{row['matched'] or row['title']}: {row['change']}",
            )

        if row is not None:
            if filepath in self.server_item_ids:
                row["server_item_id"] = self.server_item_ids[filepath]
                row["server_type"] = source if source in ("Plex", "Jellyfin") else row.get("server_type", "")
            if filepath in self.server_watched:
                row["watched"] = self.server_watched[filepath]
        if signature is not None and row is not None and self._cacheable(row):
            with self.cache_lock:
                self.scan_cache[filepath] = {
                    "version": CACHE_VERSION,
                    "signature": signature,
                    "region": region,
                    "match": match,
                    "providers_by_region": providers_by_region,
                    "row": row,
                }
        return row


# Backwards-compatible alias (StreamCheckWeb/tests used the old name).
MediaStreamCheckerApp = Engine
