"""
StreamCheck Web — browser UI for the StreamCheck scanning engine.

Run:  py -3.11 StreamCheckWeb.py
Open: http://127.0.0.1:8766

Optional environment variables:
  STREAMCHECK_PORT   change the port (default 8766)
  STREAMCHECK_TOKEN  require a login token (use ?token=... on first load)
  STREAMCHECK_HOST   bind address (default 127.0.0.1)

StreamCheck is web-only. streamcheck_core.py is the shared scanning engine
that this script imports; there is no desktop executable.
"""

import gzip
import hashlib
import io
import json
import os
import queue
import random
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from urllib.parse import quote_plus, urlparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime, timedelta

import requests
from flask import (
    Flask, Response, jsonify, make_response, render_template, request,
    send_file, stream_with_context,
)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import streamcheck_core as core  # noqa: E402
from streamcheck_db import Storage  # noqa: E402
import streamcheck_tools as tools  # noqa: E402
from streamcheck_metadata import (  # noqa: E402
    _parse_year, chapter_gaps, group_audiobooks, normalise_title,
    parse_comic_filename, read_audio_metadata, read_comic_metadata,
    shutil_which,
)
from streamcheck_providers import (  # noqa: E402,F401
    ProviderClient, parse_comicvine_issues, parse_deezer_tracks,
    parse_google_books, parse_itunes_songs, parse_musicbrainz_recordings,
    parse_open_library, parse_spotify_audiobooks, parse_spotify_tracks,
)

# Prefer IPv4 for outbound requests. Some networks advertise AAAA records
# (e.g. TMDb/CloudFront) but route IPv6 badly, and Python/urllib3 then
# stalls for minutes trying each IPv6 address before falling back — the
# wizard's "Testing…" appeared hung even though IPv4 answers in <1s.
_orig_getaddrinfo = socket.getaddrinfo


def _getaddrinfo_ipv4_first(host, port, family=0, type=0, proto=0, flags=0):
    infos = _orig_getaddrinfo(host, port, family, type, proto, flags)
    return sorted(infos, key=lambda info: 0 if info[0] == socket.AF_INET else 1)


socket.getaddrinfo = _getaddrinfo_ipv4_first

try:
    from rapidfuzz import fuzz
    HAVE_RAPIDFUZZ = True
except ImportError:  # pragma: no cover
    import difflib
    HAVE_RAPIDFUZZ = False

try:
    import openpyxl
    HAVE_XLSX = True
except ImportError:  # pragma: no cover
    HAVE_XLSX = False

try:
    import waitress
    HAVE_WAITRESS = True
except ImportError:  # pragma: no cover
    HAVE_WAITRESS = False

try:
    import ytmusicapi
    HAVE_YTMUSICAPI = True
except ImportError:  # pragma: no cover
    HAVE_YTMUSICAPI = False

APP_VERSION = "4.1.0"
PORT = int(os.environ.get("STREAMCHECK_PORT", 8766))
HOST = os.environ.get("STREAMCHECK_HOST", "127.0.0.1")
TOKEN = os.environ.get("STREAMCHECK_TOKEN", "")

DATA_DIR = os.path.join(core.CONFIG_DIR, "web")
os.makedirs(DATA_DIR, exist_ok=True)
LOG_PATH = os.path.join(DATA_DIR, "errors.log")
LOOKUP_DIR = os.path.join(DATA_DIR, "lookups")
IMDB_DIR = os.path.join(DATA_DIR, "imdb")
os.makedirs(LOOKUP_DIR, exist_ok=True)
os.makedirs(IMDB_DIR, exist_ok=True)
DB = Storage(os.path.join(DATA_DIR, "streamcheck.db"))
try:
    DB.import_legacy_lookups(LOOKUP_DIR)
except Exception:
    pass

logger = logging.getLogger("streamcheck")
logger.setLevel(logging.INFO)
if not logger.handlers:
    _log_handler = RotatingFileHandler(
        LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    _log_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%H:%M:%S"))
    logger.addHandler(_log_handler)
    logger.propagate = False

app = Flask(__name__)


class RateLimiter:
    """Token-bucket limiter shared by every worker thread."""

    def __init__(self, per_minute=240):
        self.lock = threading.Lock()
        self.rate = max(1, int(per_minute or 240))
        self.tokens = float(self.rate)
        self.updated = time.monotonic()

    def configure(self, per_minute):
        try:
            rate = max(1, int(per_minute or 240))
        except (TypeError, ValueError):
            rate = 240
        with self.lock:
            self.rate = rate
            self.tokens = min(float(self.rate), self.tokens)

    def acquire(self):
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(
                    float(self.rate),
                    self.tokens + (now - self.updated) * self.rate / 60.0,
                )
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                wait = (1 - self.tokens) * 60.0 / self.rate
            time.sleep(min(wait, 1.0))


TMDB_LIMITER = RateLimiter(240)
EXPLANATIONS = {}
IMDB_INDEX = {}
IMDB_LOCK = threading.Lock()
IMDB_META = {"loaded": False, "count": 0, "source": ""}


# ---------------------------------------------------------------------------
# Config / cache
# ---------------------------------------------------------------------------
def load_config():
    try:
        with open(core.CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(data):
    core._atomic_write_json(core.CONFIG_PATH, data, indent=2)


# Secrets may be supplied via environment variables instead of the UI/config
# file.  When set, they override posted/stored values server-side and are
# never sent to the browser.
ENV_SECRETS = {
    "api_key": "STREAMCHECK_TMDB_API_KEY",
    "spotify_client_id": "STREAMCHECK_SPOTIFY_ID",
    "spotify_client_secret": "STREAMCHECK_SPOTIFY_SECRET",
    "youtube_api_key": "STREAMCHECK_YOUTUBE_API_KEY",
    "trakt_client_id": "STREAMCHECK_TRAKT_ID",
    "comicvine_key": "STREAMCHECK_COMICVINE_KEY",
    "omdb_key": "STREAMCHECK_OMDB_KEY",
    "opensubtitles_key": "STREAMCHECK_OPENSUBTITLES_KEY",
    "lastfm_api_key": "STREAMCHECK_LASTFM_KEY",
}


def env_secret_flags():
    return {key: bool(os.environ.get(env)) for key, env in ENV_SECRETS.items()}


def apply_env_secrets(cfg):
    out = dict(cfg or {})
    for key, env in ENV_SECRETS.items():
        value = os.environ.get(env)
        if value:
            out[key] = value
    return out


@dataclass
class Settings:
    """Validated configuration (get/post-config boundary).  Secrets use
    ``repr=False`` so they never leak into logs or tracebacks."""

    api_key: str = field(default="", repr=False)
    folder: str = ""
    folders: list = field(default_factory=list)
    upgrade_min_resolution: str = ""
    upgrade_min_bitrate_kbps: int = 0
    smart_collections: list = field(default_factory=list)
    webhook_url: str = ""
    region: str = "GB"
    source: str = "Folder"
    workers: int = 4
    offline: bool = False
    exclude_keywords: str = core.DEFAULT_EXCLUSIONS
    enrich_details: bool = False
    theme: str = "Dark"
    use_tvmaze: bool = True
    use_anilist: bool = False
    omdb_key: str = field(default="", repr=False)
    review_threshold: int = 70
    server: dict = field(default_factory=dict)
    thetvdb_key: str = field(default="", repr=False)
    trakt_client_id: str = field(default="", repr=False)
    use_anidb: bool = False
    opensubtitles_key: str = field(default="", repr=False)
    use_imdb_offline: bool = True
    requests_per_minute: int = 240
    library_kind: str = "video"
    spotify_client_id: str = field(default="", repr=False)
    spotify_client_secret: str = field(default="", repr=False)
    spotify_market: str = "GB"
    use_spotify: bool = True
    use_youtube_music: bool = True
    use_deezer: bool = True
    use_apple_music: bool = True
    use_musicbrainz: bool = True
    youtube_api_key: str = field(default="", repr=False)
    check_audible: bool = True
    check_spotify_audiobooks: bool = True
    check_apple_books: bool = True
    check_google_books: bool = True
    check_kindle: bool = True
    check_kobo: bool = True
    check_kindle_comics: bool = True
    check_google_play_books: bool = True
    check_kobo_comics: bool = True
    comicvine_key: str = field(default="", repr=False)
    short_circuit_isrc: bool = True
    my_subscriptions: list = field(default_factory=list)
    subscriptions_only: bool = False
    schedule_enabled: bool = False
    schedule_time: str = "03:00"
    schedule_library: str = "video"
    notify_done: bool = False
    schedule_verify: bool = False
    lastfm_user: str = ""
    lastfm_api_key: str = field(default="", repr=False)
    quarantine_retention_days: int = 30

    def __post_init__(self):
        def clamp(value, default, lo, hi):
            try:
                return max(lo, min(hi, int(value)))
            except (TypeError, ValueError):
                return default

        self.workers = clamp(self.workers, 4, 1, 16)
        self.quarantine_retention_days = clamp(self.quarantine_retention_days, 30, 1, 3650)
        self.lastfm_user = str(self.lastfm_user or "").strip()
        # Multi-root folders: accept "a;b" in the legacy single field too.
        if not self.folders and self.folder and ";" in str(self.folder):
            self.folders = [p.strip() for p in str(self.folder).split(";") if p.strip()]
            if self.folders:
                self.folder = self.folders[0]
        self.folders = [str(p).strip() for p in (self.folders or []) if str(p).strip()]
        if self.upgrade_min_resolution not in ("", "720p", "1080p", "4K", "2160p"):
            self.upgrade_min_resolution = ""
        self.upgrade_min_bitrate_kbps = clamp(
            self.upgrade_min_bitrate_kbps, 0, 0, 2000)
        self.smart_collections = [
            c for c in (self.smart_collections or [])
            if isinstance(c, dict) and str(c.get("name") or "").strip()
        ][:50]
        self.webhook_url = str(self.webhook_url or "").strip()
        # Legacy default migration: configs saved at the old 60/min default
        # move to 240/min (TMDb's comfortable allowance) unless changed.
        if self.requests_per_minute == 60:
            self.requests_per_minute = 240
        self.review_threshold = clamp(self.review_threshold, 70, 0, 100)
        self.requests_per_minute = max(1, clamp(self.requests_per_minute, 240, 1, 3600))
        if self.theme not in ("Dark", "Light", "Glass", "Industrial", "Blueprint", "System"):
            self.theme = "Dark"
        if self.library_kind not in LIBRARY_KINDS:
            self.library_kind = "video"
        if self.schedule_library not in LIBRARY_KINDS:
            self.schedule_library = self.library_kind
        if self.source not in ("Folder", "Plex", "Jellyfin"):
            self.source = "Folder"
        for attr in ("region", "spotify_market"):
            value = str(getattr(self, attr) or "GB").strip().upper()
            setattr(self, attr, value if len(value) == 2 else "GB")
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(self.schedule_time or "")):
            self.schedule_time = "03:00"
        for name in ("offline", "enrich_details", "use_tvmaze", "use_anilist",
                     "use_anidb", "use_imdb_offline", "use_spotify",
                     "use_youtube_music", "use_deezer", "use_apple_music",
                     "use_musicbrainz", "check_audible",
                     "check_spotify_audiobooks", "check_apple_books",
                     "check_google_books", "check_kindle", "check_kobo",
                     "check_kindle_comics", "check_google_play_books",
                     "check_kobo_comics", "short_circuit_isrc",
                     "schedule_enabled", "notify_done", "schedule_verify"):
            setattr(self, name, core._as_bool(getattr(self, name), bool(getattr(self, name))))

    @classmethod
    def from_dict(cls, data):
        known = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})

    def to_dict(self):
        return asdict(self)


def load_settings():
    return Settings.from_dict(load_config())


def _db_put(kind, key, payload):
    try:
        DB.put_item(kind, key, payload)
    except Exception:
        pass


def load_video_cache():
    items = DB.load_items("video")
    if items:
        return items
    legacy = load_cache()
    if legacy:
        DB.import_legacy_items("video", legacy)
    return legacy


def load_cache():
    try:
        with open(core.CACHE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------------------
# Event hub (SSE)
# ---------------------------------------------------------------------------
class EventHub:
    def __init__(self):
        self.clients = []
        self.lock = threading.Lock()
        self.last = None

    def subscribe(self):
        client = queue.Queue(maxsize=24)
        with self.lock:
            self.clients.append(client)
            if self.last is not None:
                _event, payload = self.last
                client.put(("state", payload))  # snapshots are always "state"
        return client

    def unsubscribe(self, client):
        with self.lock:
            if client in self.clients:
                self.clients.remove(client)

    def publish(self, payload, event="state"):
        with self.lock:
            self.last = (event, payload)
            for client in list(self.clients):
                try:
                    client.put_nowait((event, payload))
                except queue.Full:
                    pass


HUB = EventHub()

STATE = {
    "scanning": False, "paused": False, "current": 0, "total": 0,
    "filename": "", "message": "Ready", "started": None, "finished": None,
    "results": 0, "services": [], "errors": [], "source": "Folder",
    "library_kind": "video", "stage": "", "held": None,
    "counts": {"video": 0, "music": 0, "audiobook": 0, "comic": 0},
}

SHRINK_MIN_ROWS = 20
SHRINK_RATIO = 0.8

# --- Music / audiobook / comic libraries (separate from the video cache) ---
AUDIO_EXTENSIONS = {
    ".mp3", ".flac", ".ogg", ".oga", ".m4a", ".m4b", ".aac", ".opus",
    ".wav", ".wma", ".aif", ".aiff", ".alac", ".ape",
}
COMIC_EXTENSIONS = {".cbz", ".cbr", ".cb7", ".cbt", ".cbta", ".pdf", ".epub"}
LIBRARY_KINDS = ("video", "music", "audiobook", "comic")

MUSIC_CACHE_PATH = os.path.join(DATA_DIR, "music_cache.json")
AUDIOBOOK_CACHE_PATH = os.path.join(DATA_DIR, "audiobook_cache.json")
COMIC_CACHE_PATH = os.path.join(DATA_DIR, "comic_cache.json")
MUSIC_CACHE_VERSION = 1

MUSIC_ROWS = []
AUDIOBOOK_ROWS = []
COMIC_ROWS = []
MUSIC_CACHE = {}
AUDIOBOOK_CACHE = {}
COMIC_CACHE = {}
LIBRARY_LOCK = threading.Lock()

SPOTIFY_TOKEN = {"access_token": None, "expires_at": 0, "client_id": ""}
SPOTIFY_LOCK = threading.Lock()


def normalise_kind(cfg):
    kind = str((cfg or {}).get("library_kind") or (cfg or {}).get("library_type") or "video").lower()
    return kind if kind in LIBRARY_KINDS else "video"


def rows_for_kind(kind):
    return {
        "music": MUSIC_ROWS, "audiobook": AUDIOBOOK_ROWS, "comic": COMIC_ROWS,
    }.get(kind, engine.all_results)


def cache_path_for_kind(kind):
    return {
        "music": MUSIC_CACHE_PATH, "audiobook": AUDIOBOOK_CACHE_PATH,
        "comic": COMIC_CACHE_PATH,
    }.get(kind, core.CACHE_PATH)


def cache_for_kind(kind):
    return {
        "music": MUSIC_CACHE, "audiobook": AUDIOBOOK_CACHE, "comic": COMIC_CACHE,
    }.get(kind, engine.scan_cache)


def set_rows_for_kind(kind, rows):
    global MUSIC_ROWS, AUDIOBOOK_ROWS, COMIC_ROWS
    if kind == "music":
        MUSIC_ROWS = rows
    elif kind == "audiobook":
        AUDIOBOOK_ROWS = rows
    elif kind == "comic":
        COMIC_ROWS = rows
    else:
        engine.all_results = rows
    _apply_history_to_rows(kind, rows)
    with STATE_LOCK:
        STATE.setdefault("counts", {}).update({
            "video": len(engine.all_results), "music": len(MUSIC_ROWS),
            "audiobook": len(AUDIOBOOK_ROWS), "comic": len(COMIC_ROWS),
        })


_EXTRAS_CACHE = {"at": 0.0, "data": {}}


def _status_extras():
    # Recomputed at most every 2 seconds: progress events fire per file.
    now = time.time()
    if _EXTRAS_CACHE["data"] and now - _EXTRAS_CACHE["at"] < 2:
        return _EXTRAS_CACHE["data"]
    data = {
        "version": APP_VERSION,
        "services": all_services(
            rows_for_kind(STATE.get("library_kind") or "video")),
        "review_counts": {
            kind: sum(1 for r in rows_for_kind(kind) if r.get("needs_review"))
            for kind in LIBRARY_KINDS
        },
        "kind_stats": {
            kind: {
                "total": len(rows_for_kind(kind)),
                "matched": sum(1 for r in rows_for_kind(kind) if r.get("on_streaming")),
                "review": sum(1 for r in rows_for_kind(kind) if r.get("needs_review")),
                "errors": sum(1 for r in rows_for_kind(kind) if _row_is_error(r)),
            }
            for kind in LIBRARY_KINDS
        },
    }
    _EXTRAS_CACHE.update(at=now, data=data)
    return data


def publish_state(event="state"):
    with STATE_LOCK:
        payload = dict(STATE)
        payload["errors"] = list(STATE["errors"][-40:])
    payload.update(_status_extras())
    HUB.publish(payload, event)


STATE_LOCK = threading.Lock()
ERROR_LOG = []
ERROR_LOG_LOCK = threading.Lock()
PAUSE_EVENT = threading.Event()   # set = running, clear = paused
PAUSE_EVENT.set()
NEGATIVE_CACHE = set()
NEGATIVE_LOCK = threading.Lock()

# One lock per lookup-cache file: worker threads must not read-modify-write
# the same JSON file concurrently (Windows replace races / lost updates).
LOOKUP_LOCKS = {}
LOOKUP_LOCKS_GUARD = threading.Lock()


def _lookup_lock(name):
    with LOOKUP_LOCKS_GUARD:
        return LOOKUP_LOCKS.setdefault(name, threading.Lock())


def add_error(message):
    entry = {"time": datetime.now().strftime("%H:%M:%S"), "message": str(message)}
    with STATE_LOCK:
        STATE["errors"].append(entry)
        STATE["errors"] = STATE["errors"][-200:]
    try:
        logger.error(entry["message"])
    except Exception:
        pass
    HUB.publish({"entry": entry}, "log")


_LOOKUP_MEM = {}


def lookup_cache(name, key, ttl=86400):
    """Provider lookup cache: in-memory hot layer over the SQLite lookups table."""
    with _lookup_lock(name):
        mem = _LOOKUP_MEM.setdefault(name, {})
        hit = mem.get(key)
        if hit is not None and time.time() - hit[0] < ttl:
            return hit[1]
        try:
            value = DB.lookup_get(name, key, ttl)
        except Exception:
            return None
        if value is not None:
            mem[key] = (time.time(), value)
        return value


def lookup_cache_set(name, key, value):
    """Store a lookup result.  Failures here are never fatal (the cache is an
    optimisation), so a locked DB just skips the write."""
    with _lookup_lock(name):
        mem = _LOOKUP_MEM.setdefault(name, {})
        if len(mem) > 50000:
            mem.clear()
        mem[key] = (time.time(), value)
        try:
            DB.lookup_put(name, key, value)
        except Exception:
            pass


PROVIDERS_CLIENT = ProviderClient(lookup_cache, lookup_cache_set)


# ---------------------------------------------------------------------------
# Headless engine adapter
# ---------------------------------------------------------------------------
def build_engine():
    engine = object.__new__(core.MediaStreamCheckerApp)
    engine.cache_lock = threading.Lock()
    engine._thread_local = threading.local()
    engine.search_cache = {}
    engine.provider_cache = {}
    engine.detail_cache = {}
    engine.server_item_ids = {}
    engine.server_watched = {}
    engine.server_guids = {}
    engine.scan_cache = {}
    engine.cancel_event = threading.Event()
    engine._ui_queue = queue.Queue()
    engine._closing = False
    engine.auth_error_shown = False
    engine.enrich_details = True
    engine.all_results = []
    engine.config = load_config()
    engine.server_config = engine.config.get("server", {})

    def headless_on_ui(func, *args):
        """Route Tk callbacks into our log instead of a Tk main loop."""
        name = getattr(func, "__name__", "")
        if name == "_log_error":
            add_error(args[0] if args else "TMDb error")
        # progress, notifications and dialogs are handled by the web layer

    engine._on_ui = headless_on_ui
    return engine


engine = build_engine()
engine.scan_cache = load_video_cache()
ORIGINAL_SEARCH_CANDIDATES = engine.search_candidates
ORIGINAL_REQUEST = engine._request_with_retry


def rate_limited_request(url, params=None, headers=None):
    if "api.themoviedb.org" in str(url):
        TMDB_LIMITER.acquire()
    return ORIGINAL_REQUEST(url, params=params, headers=headers)


engine._request_with_retry = rate_limited_request


# ---------------------------------------------------------------------------
# Matching helpers
# ---------------------------------------------------------------------------




def match_score(title, candidate, year=None, episodes=None):
    wanted = normalise_title(title)
    got = normalise_title(candidate.get("title") or "")
    if HAVE_RAPIDFUZZ:
        base = max(fuzz.WRatio(wanted, got), fuzz.token_set_ratio(wanted, got))
    else:
        base = difflib.SequenceMatcher(None, wanted, got).ratio() * 100
    if year and str(candidate.get("year") or "") == str(year):
        base += 10
    if episodes and candidate.get("media_type") == "tv":
        base += 4
    return min(100, max(0, round(base)))


def ffprobe_tags(path):
    """Read embedded IMDb/TVDB/TMDb tags from MKV/MP4 when ffprobe exists."""
    if not shutil_which("ffprobe"):
        return {}
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_format", path],
            capture_output=True, text=True, timeout=12,
        )
        tags = (json.loads(result.stdout).get("format") or {}).get("tags") or {}
        ids = {}
        for key, value in tags.items():
            lowered = key.lower().replace("_", "")
            text = str(value).strip()
            if lowered in ("imdb", "imdbid") and text.startswith("tt"):
                ids["imdb"] = text
            elif lowered in ("tmdb", "tmdbid") and text.isdigit():
                ids["tmdb"] = text
            elif lowered in ("tvdb", "tvdbid") and text.isdigit():
                ids["tvdb"] = text
        return ids
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}




def hint_ids(path, include_ffprobe=False):
    """Local ID hints. ffprobe tag reads spawn a subprocess per file, so
    they are opt-in: only used when cheap hints + search come up weak."""
    ids = {}
    hint = engine._read_nfo_hint(path)
    if hint and hint.get("tmdb_id"):
        ids["tmdb"] = str(hint["tmdb_id"])
    ids.update(engine.server_guids.get(path, {}))
    if include_ffprobe:
        for key, value in ffprobe_tags(path).items():
            ids.setdefault(key, value)
    return ids


def tmdb_find(api_key, media_type, external, value):
    """Resolve an external ID to a TMDb match via /find."""
    source = {
        "imdb": "imdb_id", "tvdb": "tvdb_id", "tmdb": "tmdb_id",
    }.get(external)
    if not source or not value or not api_key:
        return None
    if external == "tmdb":
        return engine._fetch_tmdb_by_id(api_key, media_type, value)
    try:
        url = f"https://api.themoviedb.org/3/find/{value}"
        response = engine._request_with_retry(
            url, params={"api_key": api_key, "external_source": source,
                         "language": "en-US"}
        )
        response.raise_for_status()
        key = "movie_results" if media_type == "movie" else "tv_results"
        results = response.json().get(key) or []
        if not results:
            return None
        match = engine._match_from_result(results[0])
        match["confidence"] = 100
        return match
    except (requests.RequestException, ValueError):
        return None


def tvmaze_lookup(title):
    """Free TV lookup; used to resolve a TMDb ID and to cross-check titles."""
    cache_key = normalise_title(title)
    cached = lookup_cache("tvmaze", cache_key)
    if cached is not None:
        return cached
    try:
        response = engine._request_with_retry(
            "https://api.tvmaze.com/singlesearch/shows",
            params={"q": title},
        )
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError):
        return None
    result = {
        "id": data.get("id"),
        "title": data.get("name", ""),
        "externals": data.get("externals") or {},
        "premiered": (data.get("premiered") or "")[:4],
        "runtime": data.get("runtime") or 0,
    }
    lookup_cache_set("tvmaze", cache_key, result)
    return result


def omdb_lookup(title, year, api_key):
    if not api_key:
        return None
    try:
        response = engine._request_with_retry(
            "https://www.omdbapi.com/",
            params={"t": title, "y": year or "", "apikey": api_key},
        )
        response.raise_for_status()
        data = response.json()
        imdb = data.get("imdbID")
        if data.get("Response") == "True" and imdb:
            return {"imdb": imdb, "title": data.get("Title", title)}
    except (requests.RequestException, ValueError):
        pass
    return None


def anilist_lookup(title):
    """Public GraphQL endpoint — no key. Returns an agreement signal for anime."""
    cache_key = normalise_title(title)
    cached = lookup_cache("anilist", cache_key)
    if cached is not None:
        return cached
    query = (
        "query ($q: String){ Media(search: $q, type: ANIME){ "
        "title{romaji english} seasonYear } }"
    )
    try:
        response = engine._request_with_retry(
            "https://graphql.anilist.co",
            params={"query": query, "variables": json.dumps({"q": title})},
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            return None
        media = (payload.get("data") or {}).get("Media") or {}
        names = [v for v in (media.get("title") or {}).values() if v]
        result = {"titles": names, "year": str(media.get("seasonYear") or "")}
        lookup_cache_set("anilist", cache_key, result)
        return result
    except (requests.RequestException, ValueError):
        return None


def thetvdb_lookup(key, title, media_type):
    """TheTVDB v4 — strong episode data for long-running shows."""
    if not key or media_type != "tv":
        return None
    cache_key = normalise_title(title)
    cached = lookup_cache("thetvdb", cache_key)
    if cached is not None:
        return cached
    try:
        login = requests.post(
            "https://api4.thetvdb.com/v4/login",
            json={"apiKey": key}, timeout=15,
        )
        token = ((login.json().get("data") or {}).get("token"))
        if not token:
            return None
        headers = {"Authorization": f"Bearer {token}"}
        result = requests.get(
            "https://api4.thetvdb.com/v4/search/series",
            params={"name": title}, headers=headers, timeout=15,
        )
        result.raise_for_status()
        series = (result.json().get("data") or [])
        if not series:
            lookup_cache_set("thetvdb", cache_key, None)
            return None
        item = series[0]
        ids = {}
        for remote in item.get("remoteIds") or []:
            source = str(remote.get("sourceName", "")).lower()
            if source in ("tmdb", "imdb", "tvdb") and remote.get("id"):
                ids[source] = str(remote["id"])
        out = {"title": item.get("seriesName", title), "ids": ids,
               "year": (item.get("firstAired") or "")[:4]}
        lookup_cache_set("thetvdb", cache_key, out)
        return out
    except (requests.RequestException, ValueError):
        return None


def trakt_lookup(client_id, title, media_type):
    """Trakt — id / ratings cross-reference (client id, no OAuth needed)."""
    if not client_id:
        return None
    cache_key = f"{media_type}:{normalise_title(title)}"
    cached = lookup_cache("trakt", cache_key)
    if cached is not None:
        return cached
    try:
        response = requests.get(
            "https://api.trakt.tv/search",
            params={"query": title, "type": "show" if media_type == "tv" else "movie"},
            headers={
                "trakt-api-version": "2", "trakt-api-key": client_id,
                "User-Agent": "StreamCheck",
            },
            timeout=15,
        )
        response.raise_for_status()
        data = response.json()
        if not data:
            lookup_cache_set("trakt", cache_key, None)
            return None
        ids = ((data[0].get("show") or data[0].get("movie") or {}).get("ids") or {})
        out = {"title": title, "ids": {
            key: str(value) for key, value in ids.items()
            if key in ("tmdb", "imdb", "tvdb") and value
        }}
        lookup_cache_set("trakt", cache_key, out)
        return out
    except (requests.RequestException, ValueError):
        return None


def anidb_lookup(title):
    """AniDB HTTP API — anime title cross-check (no credentials)."""
    cache_key = normalise_title(title)
    cached = lookup_cache("anidb", cache_key)
    if cached is not None:
        return cached
    try:
        import xml.etree.ElementTree as ET
        response = requests.get(
            "http://api.anidb.net:9001/httpapi",
            params={"request": "anime", "name": title},
            headers={"User-Agent": "StreamCheck"}, timeout=8,
        )
        response.raise_for_status()
        root = ET.fromstring(response.text)
        names = [node.text for node in root.findall(".//title") if node.text]
        out = {"titles": names[:12]}
        lookup_cache_set("anidb", cache_key, out)
        return out
    except (requests.RequestException, ValueError, Exception):
        return None


def opensubtitles_hash(path):
    """OpenSubtitles movie hash: size + 64 KiB head/tail, little-endian words."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            head = fh.read(65536)
            fh.seek(-65536, os.SEEK_END)
            tail = fh.read(65536)
        value = size
        for chunk in (head, tail):
            for offset in range(0, len(chunk) - 7, 8):
                value = (value + int.from_bytes(
                    chunk[offset:offset + 8], "little"
                )) & 0xFFFFFFFFFFFFFFFF
        return f"{value:016x}"
    except OSError:
        return None


def opensubtitles_lookup(path, api_key):
    """Exact release lookup via OpenSubtitles movie hash."""
    if not path or not api_key:
        return None
    movie_hash = opensubtitles_hash(path)
    if not movie_hash:
        return None
    cache_key = f"hash:{movie_hash}"
    cached = lookup_cache("opensubtitles", cache_key, ttl=86400 * 30)
    if cached is not None:
        return cached
    try:
        response = requests.get(
            "https://api.opensubtitles.com/api/v1/subtitles",
            params={"moviehash": movie_hash},
            headers={
                "X-API-Key": api_key, "User-Agent": "StreamCheck",
                "Accept": "application/json",
            },
            timeout=15,
        )
        response.raise_for_status()
        data = (response.json().get("data") or [])
        if not data:
            lookup_cache_set("opensubtitles", cache_key, None)
            return None
        attributes = data[0].get("attributes") or {}
        imdb = (
            attributes.get("moviehash_imdb")
            or (attributes.get("movie") or {}).get("imdb_id")
            or ""
        )
        out = {"imdb": imdb if str(imdb).startswith("tt") else "",
               "title": attributes.get("title", "")}
        lookup_cache_set("opensubtitles", cache_key, out)
        return out
    except (requests.RequestException, ValueError):
        return None


def load_imdb_index():
    """Lazy-load a local IMDb title.basics TSV (gzip) into a lookup index."""
    with IMDB_LOCK:
        if IMDB_META["loaded"]:
            return IMDB_INDEX
        path = os.path.join(IMDB_DIR, "title.basics.tsv.gz")
        if not os.path.isfile(path):
            IMDB_META["loaded"] = True
            return IMDB_INDEX
        import csv
        try:
            with gzip.open(path, "rt", encoding="utf-8", errors="ignore") as fh:
                reader = csv.DictReader(fh, delimiter="\t")
                for row in reader:
                    if row.get("titleType") not in ("movie", "tvMovie"):
                        continue
                    if row.get("isAdult") == "1":
                        continue
                    title = row.get("primaryTitle") or row.get("originalTitle") or ""
                    original = row.get("originalTitle") or ""
                    year = row.get("startYear") or ""
                    if year == "\\N":
                        year = ""
                    for value in (title, original):
                        norm = normalise_title(value)
                        if not norm:
                            continue
                        bucket = IMDB_INDEX.setdefault(norm, [])
                        if len(bucket) < 6:
                            bucket.append((row["tconst"], year))
            IMDB_META.update(loaded=True, count=len(IMDB_INDEX), source=path)
        except (OSError, EOFError, ValueError):
            IMDB_META["loaded"] = True
        return IMDB_INDEX


def imdb_lookup(title, year=None):
    """Offline IMDb match from the downloaded dataset."""
    index = load_imdb_index()
    if not index:
        return None
    norm = normalise_title(title)
    candidates = index.get(norm)
    if not candidates:
        prefix = norm[:4]
        if len(prefix) < 3:
            return None
        candidates = [item for key, values in index.items()
                      if key.startswith(prefix) for item in values][:40]
        if not candidates:
            return None
        scored = [(match_score(title, {"title": key, "year": values[0][1]}), values)
                  for key, values in index.items() if key.startswith(prefix)]
        scored.sort(key=lambda x: -x[0])
        candidates = scored[0][1] if scored else []
    best = None
    for imdb_id, imdb_year in candidates:
        if year and imdb_year and str(year) != str(imdb_year):
            continue
        best = imdb_id
        break
    return best or (candidates[0][0] if candidates else None)


def enhanced_search(api_key, title, media_type, year=None, filepath=None):
    """Multi-source matching with an auditable score breakdown."""
    cfg = CURRENT_CFG.get("cfg", {})
    key = (title.lower(), media_type, year)
    episodes = core._parse_episode_info(filepath)[1] if filepath else []
    explanation = {
        "query": title, "media_type": media_type, "year": year or "",
        "sources_tried": [], "source_won": "", "base_score": 0,
        "year_bonus": 0, "episode_bonus": 0, "agreement_bonus": 0,
        "final_confidence": 0, "candidate_title": "", "notes": [],
    }

    def remember(result, source_name):
        result = dict(result)
        result["source"] = source_name
        result["explanation"] = dict(explanation)
        result["explanation"]["source_won"] = source_name
        result["explanation"]["final_confidence"] = result.get("confidence", 0)
        result["explanation"]["candidate_title"] = result.get("title", "")
        if filepath:
            EXPLANATIONS[filepath] = result["explanation"]
        return result

    # 1. Ground truth: server GUIDs, NFO ids and MKV tags.
    if filepath:
        hints = hint_ids(filepath)
        explanation["sources_tried"].append("local ids")
        for external, value in hints.items():
            match = tmdb_find(api_key, media_type, external, value)
            if match:
                match["confidence"] = 100
                explanation["notes"].append(f"resolved via {external}={value}")
                return remember(match, f"local:{external}")

    # 2. OpenSubtitles hash (exact release) when keyed.
    if filepath and cfg.get("opensubtitles_key"):
        explanation["sources_tried"].append("OpenSubtitles hash")
        found = opensubtitles_lookup(filepath, cfg["opensubtitles_key"])
        if found and found.get("imdb"):
            match = tmdb_find(api_key, media_type, "imdb", found["imdb"])
            if match:
                match["confidence"] = 100
                return remember(match, "opensubtitles")

    # 3. Known miss.
    with NEGATIVE_LOCK:
        if key in NEGATIVE_CACHE:
            return None

    candidates = []
    explanation["sources_tried"].append("TMDb search")
    try:
        candidates = ORIGINAL_SEARCH_CANDIDATES(
            api_key, title, media_type, year=year, limit=8
        )
    except requests.RequestException:
        pass
    for candidate in candidates:
        candidate["media_type"] = media_type
        score = match_score(title, candidate, year, episodes)
        candidate["confidence"] = score
        candidate["source"] = "tmdb"

    agreement = 0
    # 4. Local offline IMDb dataset.
    if cfg.get("use_imdb_offline", True) and IMDB_META.get("count"):
        explanation["sources_tried"].append("local IMDb")
        imdb_id = imdb_lookup(title, year)
        if imdb_id:
            match = tmdb_find(api_key, media_type, "imdb", imdb_id)
            if match:
                match["confidence"] = max(match.get("confidence", 0), 96)
                match["source"] = "imdb-offline"
                candidates.append(match)

    # 5. TVmaze cross-check (TV only, no key).
    if media_type == "tv" and cfg.get("use_tvmaze", True):
        explanation["sources_tried"].append("TVmaze")
        tv = tvmaze_lookup(title)
        if tv:
            for external in ("imdb", "tvdb"):
                value = tv["externals"].get(external)
                if value:
                    match = tmdb_find(api_key, media_type, external, value)
                    if match:
                        match["confidence"] = max(
                            match.get("confidence", 0),
                            match_score(title, match, year, episodes),
                        )
                        match["source"] = f"tvmaze:{external}"
                        candidates.append(match)
                        break
            if tv["title"] and match_score(title, {"title": tv["title"]}) >= 80:
                agreement += 12

    # 6. TheTVDB v4 (keyed).
    if cfg.get("thetvdb_key") and media_type == "tv":
        explanation["sources_tried"].append("TheTVDB")
        tvdb = thetvdb_lookup(cfg["thetvdb_key"], title, media_type)
        if tvdb:
            for external, value in tvdb["ids"].items():
                match = tmdb_find(api_key, media_type, external, value)
                if match:
                    match["confidence"] = max(match.get("confidence", 0), 95)
                    match["source"] = "thetvdb"
                    candidates.append(match)
                    break
            if tvdb["title"] and match_score(title, {"title": tvdb["title"]}) >= 80:
                agreement += 8

    # 7. Trakt cross-reference (client id).
    if cfg.get("trakt_client_id"):
        explanation["sources_tried"].append("Trakt")
        trakt = trakt_lookup(cfg["trakt_client_id"], title, media_type)
        if trakt:
            for external, value in trakt["ids"].items():
                match = tmdb_find(api_key, media_type, external, value)
                if match:
                    match["confidence"] = max(match.get("confidence", 0), 94)
                    match["source"] = "trakt"
                    candidates.append(match)
                    break

    # 8. OMDb keyed lookup.
    if cfg.get("omdb_key"):
        explanation["sources_tried"].append("OMDb")
        found = omdb_lookup(title, year, cfg["omdb_key"])
        if found and found.get("imdb"):
            match = tmdb_find(api_key, media_type, "imdb", found["imdb"])
            if match:
                match["confidence"] = max(match.get("confidence", 0), 92)
                match["source"] = "omdb"
                candidates.append(match)

    # 9. AniDB / AniList agreement signals for anime.
    if cfg.get("use_anidb") and media_type == "tv":
        explanation["sources_tried"].append("AniDB")
        anime = anidb_lookup(title)
        if anime and any(match_score(title, {"title": n}) >= 80
                         for n in anime["titles"]):
            agreement += 8
    if cfg.get("use_anilist") and media_type == "tv":
        explanation["sources_tried"].append("AniList")
        anime = anilist_lookup(title)
        if anime and any(match_score(title, {"title": n}) >= 80
                         for n in anime["titles"]):
            agreement += 8

    # 8b. Embedded ffprobe tags: only worth a subprocess per file when every
    # cheaper source above came up weak (< review threshold).
    if filepath and max((c.get("confidence", 0) for c in candidates),
                        default=0) < int(cfg.get("review_threshold", 70)):
        ff_hints = ffprobe_tags(filepath)
        if ff_hints:
            explanation["sources_tried"].append("ffprobe tags")
        for external, value in ff_hints.items():
            if external in hints:
                continue
            match = tmdb_find(api_key, media_type, external, value)
            if match:
                match["confidence"] = 100
                return remember(match, f"ffprobe:{external}")

    if not candidates:
        with NEGATIVE_LOCK:
            NEGATIVE_CACHE.add(key)
        return None

    for candidate in candidates:
        candidate["confidence"] = min(100, candidate.get("confidence", 0) + agreement)
    candidates.sort(key=lambda c: (c.get("confidence", 0),
                                   1 if c.get("source") != "tmdb" else 0), reverse=True)
    best = candidates[0]
    if best.get("confidence", 0) < int(cfg.get("review_threshold", 70)):
        best["needs_review"] = True

    explanation["agreement_bonus"] = agreement
    explanation["year_bonus"] = 10 if year else 0
    explanation["episode_bonus"] = 4 if episodes else 0
    explanation["base_score"] = max(0, best.get("confidence", 0) - agreement
                                    - explanation["year_bonus"]
                                    - explanation["episode_bonus"])
    explanation["final_confidence"] = best.get("confidence", 0)
    return remember(best, best.get("source", "tmdb"))


CURRENT_CFG = {"cfg": {}}
engine.search_tmdb = enhanced_search


# ---------------------------------------------------------------------------
# Music / audiobook / comic: metadata, provider matching and row builders
# ---------------------------------------------------------------------------
def http_json(url, params=None, headers=None, timeout=12, retries=2):
    """Best-effort JSON GET with 429/5xx backoff. Returns None on failure."""
    last = None
    for attempt in range(retries + 1):
        try:
            response = requests.get(url, params=params, headers=headers, timeout=timeout)
            if response.status_code == 429 or 500 <= response.status_code < 600:
                last = response
                if attempt < retries:
                    time.sleep(random.uniform(0.6, 1.6) * (attempt + 1))
                    continue
                return None
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError):
            return None
    return last
















def score_track_candidate(local, cand):
    """0-100 score for an external music candidate against local tags."""
    title_score = match_score(local.get("title", ""), {"title": cand.get("title", "")})
    artist_score = match_score(local.get("artist", ""), {"title": cand.get("artist", "")})
    score = round(title_score * 0.6 + artist_score * 0.4)
    local_isrc = re.sub(r"[^A-Z0-9]", "", str(local.get("isrc", "")).upper())
    cand_isrc = re.sub(r"[^A-Z0-9]", "", str(cand.get("isrc", "")).upper())
    if local_isrc and cand_isrc and local_isrc == cand_isrc:
        return 100
    local_dur = int(local.get("duration_sec") or 0)
    cand_dur = int(cand.get("duration_sec") or 0)
    if local_dur and cand_dur:
        diff = abs(local_dur - cand_dur)
        if diff <= 2:
            score += 10
        elif diff <= 5:
            score += 5
        elif diff > 30:
            score -= 20
        elif diff > 15:
            score -= 10
    if local.get("album") and cand.get("album"):
        if normalise_title(local["album"]) == normalise_title(cand["album"]):
            score += 5
    if _parse_year(str(local.get("year", ""))) and \
            _parse_year(str(local.get("year", ""))) == _parse_year(str(cand.get("year", ""))):
        score += 3
    return max(0, min(100, score))


def spotify_access_token(cfg):
    client_id = str(cfg.get("spotify_client_id") or "").strip()
    client_secret = str(cfg.get("spotify_client_secret") or "").strip()
    if not client_id or not client_secret:
        return None
    with SPOTIFY_LOCK:
        if (SPOTIFY_TOKEN["access_token"]
                and SPOTIFY_TOKEN.get("client_id") == client_id
                and SPOTIFY_TOKEN["expires_at"] > time.time() + 30):
            return SPOTIFY_TOKEN["access_token"]
        try:
            response = requests.post(
                "https://accounts.spotify.com/api/token",
                data={"grant_type": "client_credentials"},
                auth=(client_id, client_secret), timeout=15,
            )
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError):
            return None
        SPOTIFY_TOKEN["access_token"] = data.get("access_token")
        SPOTIFY_TOKEN["client_id"] = client_id
        SPOTIFY_TOKEN["expires_at"] = time.time() + int(data.get("expires_in", 3600) or 3600)
        return SPOTIFY_TOKEN["access_token"]




def spotify_track_search(local, cfg):
    token = spotify_access_token(cfg)
    if not token:
        return []
    isrc = re.sub(r"[^A-Z0-9]", "", str(local.get("isrc", "")).upper())
    if isrc:
        query = f"isrc:{isrc}"
    elif local.get("artist"):
        query = f'track:"{local["title"]}" artist:"{local["artist"]}"'
    else:
        query = local.get("title", "")
    payload = http_json(
        "https://api.spotify.com/v1/search",
        params={"q": query, "type": "track", "limit": 5,
                "market": cfg.get("spotify_market") or cfg.get("region") or "GB"},
        headers={"Authorization": f"Bearer {token}"},
    )
    return parse_spotify_tracks(payload)




def deezer_track_search(local):
    key = f"{normalise_title(local.get('artist',''))}|{normalise_title(local.get('title',''))}"

    def fetch():
        query = f'artist:"{local.get("artist","")}" track:"{local.get("title","")}"'
        payload = http_json("https://api.deezer.com/search",
                            params={"q": query, "limit": 5})
        return parse_deezer_tracks(payload) if payload is not None else None

    return PROVIDERS_CLIENT.cached("deezer", key, 86400 * 14, fetch)


def itunes_track_search(local, cfg):
    key = f"{cfg.get('region','GB')}|{normalise_title(local.get('artist',''))}|{normalise_title(local.get('title',''))}"

    def fetch():
        payload = http_json(
            "https://itunes.apple.com/search",
            params={"term": f"{local.get('artist','')} {local.get('title','')}".strip(),
                    "entity": "song", "limit": 5,
                    "country": (cfg.get("spotify_market") or cfg.get("region") or "GB").upper()},
        )
        return parse_itunes_songs(payload) if payload is not None else None

    return PROVIDERS_CLIENT.cached("itunes", key, 86400 * 14, fetch)


def musicbrainz_track_search(local):
    key = f"{normalise_title(local.get('artist',''))}|{normalise_title(local.get('title',''))}"

    def fetch():
        query = f'recording:"{local.get("title","")}"'
        if local.get("artist"):
            query += f' AND artist:"{local["artist"]}"'
        payload = http_json(
            "https://musicbrainz.org/ws/2/recording/",
            params={"query": query, "fmt": "json", "limit": 5},
            headers={"User-Agent": "StreamCheck/2.1 (local-media checker)"},
            timeout=15, retries=3,
        )
        return parse_musicbrainz_recordings(payload) if payload is not None else None

    return PROVIDERS_CLIENT.cached("musicbrainz", key, 86400 * 30, fetch)


def youtube_music_search(local, cfg):
    """ytmusicapi when installed, else a plain search link (unverified)."""
    query = f"{local.get('artist','')} {local.get('title','')}".strip()
    if HAVE_YTMUSICAPI:
        try:
            yt = ytmusicapi.YTMusic()
            results = yt.search(query, filter="songs", limit=3) or []
        except Exception:
            results = []
        candidates = []
        for item in results:
            artists = item.get("artists") or []
            thumbs = item.get("thumbnails") or []
            candidates.append({
                "title": item.get("title", ""),
                "artist": ", ".join(a.get("name", "") for a in artists if isinstance(a, dict)),
                "album": (item.get("album") or {}).get("name", "") if isinstance(item.get("album"), dict) else "",
                "duration_sec": int(item.get("duration_seconds") or 0),
                "url": f"https://music.youtube.com/watch?v={item.get('videoId','')}" if item.get("videoId") else "",
                "external_id": item.get("videoId", ""),
                "artwork_url": thumbs[-1].get("url", "") if thumbs else "",
            })
        if candidates:
            return candidates, "ytmusicapi"
    api_key = str(cfg.get("youtube_api_key") or "").strip()
    if api_key:
        payload = http_json(
            "https://www.googleapis.com/youtube/v3/search",
            params={"part": "snippet", "type": "video", "videoCategoryId": "10",
                    "q": query, "maxResults": 3, "key": api_key},
        )
        candidates = []
        for item in (payload or {}).get("items") or []:
            video_id = (item.get("id") or {}).get("videoId", "")
            candidates.append({
                "title": local.get("title", ""), "artist": local.get("artist", ""),
                "url": f"https://music.youtube.com/watch?v={video_id}" if video_id else "",
                "external_id": video_id,
            })
        return candidates, "youtube-api"
    return [{
        "title": local.get("title", ""), "artist": local.get("artist", ""),
        "url": f"https://music.youtube.com/search?q={quote_plus(query)}",
        "external_id": "", "search_link": True,
    }], "search-link"


def best_candidate(local, candidates):
    best, best_score = None, -1
    for cand in candidates or []:
        score = score_track_candidate(local, cand)
        cand = dict(cand, confidence=score)
        if score > best_score:
            best, best_score = cand, score
    return best


class Item(dict):
    """Unified library item passed through matching.

    The dict payload is the metadata mapping existing readers/matchers use
    (``item.get("title")`` etc.); ``kind``/``key``/``path``/``files`` carry the
    unified pipeline identity (cache key = ``key``, display path = ``path``).
    """

    def __init__(self, kind, key, path, meta=None, files=None):
        super().__init__(meta or {})
        self.kind = kind
        self.key = key
        self.path = path
        self.files = list(files or [path])
        self.setdefault("filepath", path)


@dataclass
class ProviderPlugin:
    """One external service that can be checked for an item.

    ``search(item, cfg, ctx)`` returns candidate dicts (the shapes the
    existing parsers produce).  A candidate may preset ``confidence`` or be
    ``direct`` (link-based services such as Audible/Kobo search links, with a
    predetermined ``status``).  ``role`` is ``provider`` (streaming/store
    hit), ``biblio`` (Google Books/Open Library ISBN resolution) or
    ``crosscheck`` (MusicBrainz agreement signal, no hit emitted).
    """

    name: str
    kinds: frozenset
    search: object
    role: str = "provider"
    enabled: object = field(default=lambda cfg: True)
    label: object = None  # str, callable(cfg, item), or None -> name

    def tried_label(self, cfg, item):
        if callable(self.label):
            return self.label(cfg, item)
        return self.label or self.name


def _score_candidate(kind, item, cand):
    if cand.get("confidence") is not None:
        return int(cand["confidence"])
    if kind == "music":
        return score_track_candidate(item, cand)
    if kind == "comic":
        title = " ".join(x for x in [item.get("series", ""), item.get("issue_title", "")] if x)
        return score_book_candidate(title, item.get("writer", ""), item.get("year"), cand)
    return score_book_candidate(
        item.get("title", ""), item.get("author", ""), item.get("year"), cand)


def _best_scored(kind, item, candidates):
    best, best_score = None, -1
    for cand in candidates or []:
        score = _score_candidate(kind, item, cand)
        if score > best_score:
            best, best_score = dict(cand, confidence=score), score
    return best, best_score


def run_providers(kind, item, cfg, ctx=None, roles=("provider", "crosscheck")):
    """Run every enabled plugin for ``kind`` and normalise hits.

    Returns ``{"hits": [...], "tried": [...], "notes": [...]}``; crosscheck
    best candidates are stored in ``ctx["crosscheck"][name]``.  A failing
    provider never fails the item — it becomes a note.
    """
    ctx = ctx if ctx is not None else {}
    hits, tried, notes = [], [], []
    for plugin in get_providers():
        if kind not in plugin.kinds or plugin.role not in roles:
            continue
        try:
            if not plugin.enabled(cfg):
                continue
        except Exception:
            continue
        tried.append(plugin.tried_label(cfg, item))
        notes_before = len(notes)
        try:
            candidates = plugin.search(item, cfg, ctx) or []
        except Exception as exc:  # one bad provider must not kill the track
            notes.append(f"{plugin.name}: {exc}")
            continue
        notes.extend(ctx.pop("_plugin_notes", []))
        if plugin.role == "crosscheck":
            best, _score = _best_scored(kind, item, candidates)
            if best:
                ctx.setdefault("crosscheck", {})[plugin.name] = best
            continue
        if not candidates:
            if len(notes) == notes_before:
                notes.append(f"{plugin.name}: no candidate")
            continue
        if candidates[0].get("direct"):
            best = candidates[0]
        else:
            best, _score = _best_scored(kind, item, candidates)
        if not best:
            continue
        status = best.get("status") if best.get("direct") else (
            "search_link" if best.get("search_link") else "found")
        hits.append({
            "name": plugin.name, "url": best.get("url", ""),
            "status": status,
            "confidence": (None if status == "search_link"
                           else best.get("confidence")),
            "external_id": best.get("external_id", ""),
            "album": best.get("album", ""),
            "artwork_url": best.get("artwork_url", ""),
            "preview_url": best.get("preview_url", ""),
            "matched_title": best.get("title", ""),
            "matched_artist": best.get("artist", ""),
        })
        if kind == "music" and cfg.get("short_circuit_isrc", True) \
                and not best.get("direct"):
            item_isrc = re.sub(r"[^A-Z0-9]", "", str(item.get("isrc", "")).upper())
            cand_isrc = re.sub(r"[^A-Z0-9]", "", str(best.get("isrc", "")).upper())
            if item_isrc and cand_isrc and item_isrc == cand_isrc:
                notes.append("Exact ISRC match — remaining services skipped")
                break
    return {"hits": hits, "tried": tried, "notes": notes}


def get_providers():
    """Registry of streaming/store/crosscheck plugins (built per call so
    monkeypatched search helpers in tests are honoured)."""
    P = ProviderPlugin
    return [
        # --- music ---
        P("Spotify", frozenset({"music"}),
          search=lambda i, c, x: (
              spotify_track_search(i, c)
              if (c.get("spotify_client_id") and c.get("spotify_client_secret"))
              else [{"direct": True, "status": "search_link",
                     "title": i.get("title", ""), "artist": i.get("artist", ""),
                     "url": "https://open.spotify.com/search/" + quote_plus(
                         f"{i.get('artist','')} {i.get('title','')}".strip())}]),
          enabled=lambda c: c.get("use_spotify", True),
          label=lambda c, i: ("Spotify" if (c.get("spotify_client_id")
                                            and c.get("spotify_client_secret"))
                              else "Spotify (needs Client ID/Secret)")),
        P("YouTube Music", frozenset({"music"}),
          search=lambda i, c, x: youtube_music_search(i, c)[0],
          enabled=lambda c: c.get("use_youtube_music", True),
          label=lambda c, i: "YouTube Music"),
        P("Deezer", frozenset({"music"}),
          search=lambda i, c, x: deezer_track_search(i),
          enabled=lambda c: c.get("use_deezer", True)),
        P("Apple Music", frozenset({"music"}),
          search=lambda i, c, x: itunes_track_search(i, c),
          enabled=lambda c: c.get("use_apple_music", True),
          label="iTunes/Apple Music"),
        P("MusicBrainz", frozenset({"music"}), role="crosscheck",
          search=lambda i, c, x: musicbrainz_track_search(i),
          enabled=lambda c: c.get("use_musicbrainz", True)),
        # --- audiobooks ---
        P("Audible", frozenset({"audiobook"}),
          search=lambda i, c, x: [{
              "direct": True,
              "status": "found" if i.get("asin") else "search_link",
              "confidence": 100 if i.get("asin") else None,
              "title": i.get("title", ""), "artist": i.get("author", ""),
              "external_id": i.get("asin", ""),
              "url": (f"https://www.{AUDIBLE_DOMAINS.get((c.get('region') or 'GB').upper(), 'audible.co.uk')}/pd/{i['asin']}"
                      if i.get("asin") else
                      search_url("https://www." + AUDIBLE_DOMAINS.get(
                          (c.get("region") or "GB").upper(), "audible.co.uk")
                          + "/search?keywords={q}",
                          f"{i.get('author','')} {i.get('title','')}")),
          }],
          enabled=lambda c: c.get("check_audible", True)),
        P("Spotify", frozenset({"audiobook"}),
          search=lambda i, c, x: _spotify_audiobook_candidates(i, c, x),
          enabled=lambda c: c.get("check_spotify_audiobooks", True),
          label="Spotify audiobooks"),
        P("Apple Books", frozenset({"audiobook"}),
          search=lambda i, c, x: [
              dict(cand, confidence=_score_candidate("audiobook", i, cand))
              for cand in apple_books_search(i, c)
              if _score_candidate("audiobook", i, cand) >= 60],
          enabled=lambda c: c.get("check_apple_books", True)),
        P("Kindle / Amazon", frozenset({"audiobook"}),
          search=lambda i, c, x: [{
              "direct": True,
              "status": "link" if x.get("isbn") else "search_link",
              "title": i.get("title", ""), "artist": i.get("author", ""),
              "external_id": re.sub(r"[^0-9Xx]", "", str(x.get("isbn") or "")),
              "url": (amazon_product_url(x.get("isbn"), c.get("region") or "GB")
                      if x.get("isbn") else
                      search_url("https://" + AMAZON_DOMAINS.get(
                          (c.get("region") or "GB").upper(), "amazon.co.uk")
                          + "/s?k={q}+kindle",
                          f"{i.get('author','')} {i.get('title','')}")),
          }],
          enabled=lambda c: c.get("check_kindle", True)),
        P("Kobo", frozenset({"audiobook"}),
          search=lambda i, c, x: [{
              "direct": True, "status": "search_link",
              "title": i.get("title", ""), "artist": i.get("author", ""),
              "url": search_url("https://www.kobo.com/search?query={q}",
                                f"{i.get('author','')} {i.get('title','')}"),
          }],
          enabled=lambda c: c.get("check_kobo", True)),
        # --- comics ---
        P("Kindle / comiXology", frozenset({"comic"}),
          search=lambda i, c, x: [{
              "direct": True,
              "status": "link" if x.get("isbn") else "search_link",
              "title": x.get("query_title", ""), "artist": i.get("publisher", ""),
              "external_id": re.sub(r"[^0-9Xx]", "", str(x.get("isbn") or "")),
              "url": (amazon_product_url(x.get("isbn"), c.get("region") or "GB")
                      if x.get("isbn") else
                      search_url("https://" + AMAZON_DOMAINS.get(
                          (c.get("region") or "GB").upper(), "amazon.co.uk")
                          + "/s?k={q}+comixology", x.get("query_title", ""))),
          }],
          enabled=lambda c: c.get("check_kindle_comics", True)),
        P("Google Play Books", frozenset({"comic"}),
          search=lambda i, c, x: (
              [{"direct": True, "status": "found",
                "confidence": x.get("biblio_score"),
                "title": x.get("query_title", ""), "artist": i.get("writer", ""),
                "external_id": (x.get("biblio_best") or {}).get("external_id", ""),
                "artwork_url": (x.get("biblio_best") or {}).get("artwork_url", ""),
                "url": ((x.get("biblio_best") or {}).get("info_url")
                        or (x.get("biblio_best") or {}).get("url", ""))}]
              if x.get("biblio_best") and (x.get("biblio_score") or -1) >= 60 else
              [{"direct": True, "status": "search_link",
                "title": x.get("query_title", ""), "artist": i.get("writer", ""),
                "url": search_url(
                    "https://play.google.com/store/search?q={q}&c=books",
                    x.get("query_title", ""))}]),
          enabled=lambda c: c.get("check_google_play_books", True)),
        P("Kobo", frozenset({"comic"}),
          search=lambda i, c, x: [{
              "direct": True, "status": "search_link",
              "title": x.get("query_title", ""), "artist": i.get("publisher", ""),
              "url": search_url("https://www.kobo.com/search?query={q}",
                                x.get("query_title", "")),
          }],
          enabled=lambda c: c.get("check_kobo_comics", True)),
        P("ComicVine", frozenset({"comic"}),
          search=lambda i, c, x: _comicvine_candidates(i, c),
          enabled=lambda c: bool(c.get("comicvine_key"))),
    ]


def _spotify_audiobook_candidates(book, cfg, ctx):
    if not (cfg.get("spotify_client_id") and cfg.get("spotify_client_secret")):
        ctx.setdefault("_plugin_notes", []).append(
            "Spotify: add Client ID/Secret to check audiobooks")
        return []
    candidates = spotify_audiobook_search(book, cfg)
    if not candidates:
        ctx.setdefault("_plugin_notes", []).append(
            "Spotify: no audiobook match in this market")
    return candidates


def _comicvine_candidates(meta, cfg):
    hits = comicvine_search(meta.get("series", ""), meta.get("number", ""),
                            cfg["comicvine_key"])
    exact = next((h for h in hits
                  if str(h.get("number")) == str(meta.get("number", ""))), None)
    if not exact:
        return []
    return [dict(exact, confidence=90, title=exact.get("title", ""),
                 artist=meta.get("publisher", ""))]


def get_biblio_providers():
    """Bibliographic (ISBN/title) resolvers shared by audiobooks/comics."""
    P = ProviderPlugin
    return [
        P("Google Books", frozenset({"audiobook", "comic"}), role="biblio",
          search=lambda i, c, x: google_books_search(
              x.get("query_title") or i.get("title", ""),
              i.get("author") or i.get("writer", ""), i.get("isbn", "")),
          enabled=lambda c: c.get("check_google_books", True)),
        P("Open Library", frozenset({"audiobook"}), role="biblio",
          search=lambda i, c, x: open_library_search(
              i.get("title", ""), i.get("author", ""))),
    ]


def resolve_bibliographic(kind, item, cfg, ctx, tried, notes):
    """Run biblio plugins in order; audiobooks stop at the first strong hit
    (preserving the Google Books -> Open Library fallback).  Returns a dict
    with per-source best candidates/scores for the matcher to use."""
    ctx = ctx if ctx is not None else {}
    scored_by_source = {}
    best_overall, best_score = None, -1
    for plugin in get_biblio_providers():
        if kind not in plugin.kinds:
            continue
        try:
            if not plugin.enabled(cfg):
                continue
        except Exception:
            continue
        tried.append(plugin.name)
        try:
            candidates = plugin.search(item, cfg, ctx) or []
        except Exception as exc:
            notes.append(f"{plugin.name}: {exc}")
            continue
        scored = []
        for cand in candidates:
            scored.append((cand, _score_candidate(kind, item, cand)))
        scored_by_source[plugin.name] = scored
        for cand, score in scored:
            if score > best_score:
                best_overall, best_score = cand, score
        if kind == "audiobook" and best_score >= 70:
            break
    ctx["biblio_scored"] = scored_by_source
    return {"best": best_overall, "best_score": best_score,
            "by_source": scored_by_source}


def _best_of(scored):
    if not scored:
        return None, -1
    return max(scored, key=lambda pair: pair[1])


def match_music_track(local, cfg):
    """Check one track against the enabled streaming/catalogue services."""
    threshold = _cfg_int(cfg, "review_threshold", 70, 0, 100)
    ctx = {}
    result = run_providers("music", local, cfg, ctx)
    providers, tried, notes = result["hits"], result["tried"], result["notes"]
    mb = (ctx.get("crosscheck") or {}).get("MusicBrainz") or {}
    mb_id = mb.get("external_id", "")
    if mb and local.get("isrc") and mb.get("isrc") and \
            re.sub(r"[^A-Z0-9]", "", str(local["isrc"]).upper()) == \
            re.sub(r"[^A-Z0-9]", "", str(mb["isrc"]).upper()):
        notes.append("MusicBrainz ISRC matches local tags")

    found = [p for p in providers if p["status"] == "found" and (p["confidence"] or 0) >= 60]
    confirmed = [p for p in found if (p["confidence"] or 0) >= threshold]
    best_conf = max([p["confidence"] or 0 for p in found], default=0)
    agreement = 8 * max(0, len(found) - 1)
    if agreement:
        notes.append(f"{len(found)} services agree on this recording (+{agreement})")
    confidence = min(100, best_conf + agreement) if found else (best_conf or 0)
    artwork = next((p["artwork_url"] for p in providers if p.get("artwork_url")), "")
    preview = next((p["preview_url"] for p in providers if p.get("preview_url")), "")
    primary = None
    for preferred in ("Spotify", "YouTube Music", "Apple Music", "Deezer"):
        primary = next((p for p in confirmed if p["name"] == preferred), None) or primary
    if primary is None:
        primary = confirmed[0] if confirmed else None
    explanation = {
        "query": f"{local.get('artist','')} — {local.get('title','')}",
        "sources_tried": tried,
        "source_won": primary["name"] if primary else "",
        "base_score": best_conf, "agreement_bonus": agreement,
        "year_bonus": 0, "episode_bonus": 0,
        "final_confidence": confidence,
        "candidate_title": (primary or {}).get("matched_title", "") if primary else "",
        "candidate_artist": (primary or {}).get("matched_artist", "") if primary else "",
        "isrc": local.get("isrc", ""), "musicbrainz_id": mb_id,
        "notes": notes,
    }
    return {
        "providers": providers, "confirmed": [p["name"] for p in confirmed],
        "confidence": confidence, "needs_review": confidence < threshold,
        "artwork_url": artwork, "preview_url": preview,
        "primary_url": (primary or {}).get("url", "") if primary else "",
        "explanation": explanation,
    }



AUDIBLE_DOMAINS = {
    "GB": "audible.co.uk", "US": "audible.com", "CA": "audible.ca",
    "AU": "audible.com.au", "DE": "audible.de", "FR": "audible.fr",
}
AMAZON_DOMAINS = {
    "GB": "amazon.co.uk", "US": "amazon.com", "CA": "amazon.ca",
    "AU": "amazon.com.au", "DE": "amazon.de", "FR": "amazon.fr",
}


def isbn10_from_isbn13(isbn13):
    digits = re.sub(r"[^0-9Xx]", "", str(isbn13 or ""))
    if len(digits) != 13 or not digits.startswith("978"):
        return ""
    core = digits[3:12]
    total = sum(int(d) * (10 - i) for i, d in enumerate(core))
    check = (11 - (total % 11)) % 11
    return core + ("X" if check == 10 else str(check))


def amazon_product_url(isbn, region):
    domain = AMAZON_DOMAINS.get((region or "GB").upper(), "amazon.co.uk")
    asin = isbn10_from_isbn13(isbn) or re.sub(r"[^0-9Xx]", "", str(isbn or ""))
    return f"https://www.{domain}/dp/{asin}" if asin else ""


def search_url(template, query):
    return template.format(q=quote_plus(str(query).strip()))


# ---------------- Audiobooks ----------------










def spotify_audiobook_search(book, cfg):
    token = spotify_access_token(cfg)
    if not token:
        return []
    query = f'title:"{book["title"]}"'
    if book.get("author"):
        query += f' author:"{book["author"]}"'
    payload = http_json(
        "https://api.spotify.com/v1/search",
        params={"q": query, "type": "audiobook", "limit": 5,
                "market": cfg.get("spotify_market") or cfg.get("region") or "GB"},
        headers={"Authorization": f"Bearer {token}"},
    )
    return parse_spotify_audiobooks(payload)




def google_books_search(title, author="", isbn=""):
    cache_key = f"{normalise_title(author)}|{normalise_title(title)}|{isbn}"

    def fetch():
        if isbn:
            query = f"isbn:{isbn}"
        elif author:
            query = f'intitle:"{title}" inauthor:"{author}"'
        else:
            query = f'intitle:"{title}"'
        payload = http_json("https://www.googleapis.com/books/v1/volumes",
                            params={"q": query, "maxResults": 5})
        return parse_google_books(payload) if payload is not None else None

    return PROVIDERS_CLIENT.cached("google_books", cache_key, 86400 * 30, fetch)


def open_library_search(title, author=""):
    cache_key = f"{normalise_title(author)}|{normalise_title(title)}"

    def fetch():
        params = {"title": title, "limit": 5}
        if author:
            params["author"] = author
        payload = http_json("https://openlibrary.org/search.json", params=params)
        return parse_open_library(payload) if payload is not None else None

    return PROVIDERS_CLIENT.cached("open_library", cache_key, 86400 * 30, fetch)


def score_book_candidate(title, author, year, cand):
    score = match_score(title, {"title": cand.get("title", "")})
    if author:
        score = round(score * 0.65 + match_score(author, {"title": cand.get("artist", "")}) * 0.35)
    if _parse_year(str(year or "")) and \
            _parse_year(str(year or "")) == _parse_year(str(cand.get("year", ""))):
        score += 5
    return max(0, min(100, score))


def apple_books_search(book, cfg):
    """iTunes Search API audiobook candidates for a book."""
    region = (cfg.get("region") or "GB").upper()
    payload = http_json(
        "https://itunes.apple.com/search",
        params={"term": f"{book.get('author','')} {book['title']}".strip(),
                "entity": "audiobook", "limit": 5, "country": region},
    )
    out = []
    for item in (payload or {}).get("results") or []:
        out.append({
            "title": item.get("trackName") or item.get("collectionName", ""),
            "artist": item.get("artistName", ""),
            "year": _parse_year(item.get("releaseDate", "")),
            "url": item.get("trackViewUrl") or item.get("collectionViewUrl", ""),
            "external_id": str(item.get("trackId") or item.get("collectionId", "")),
            "artwork_url": item.get("artworkUrl100", "").replace(
                "100x100bb.jpg", "600x600bb.jpg"),
        })
    return out


def match_audiobook(book, cfg):
    threshold = _cfg_int(cfg, "review_threshold", 70, 0, 100)
    tried, notes = [], []
    ctx = {}
    biblio = resolve_bibliographic("audiobook", book, cfg, ctx, tried, notes)
    google_scored = biblio["by_source"].get("Google Books", [])
    best_gb, best_gb_score = _best_of(google_scored)
    isbn = book.get("isbn", "")
    if best_gb and best_gb_score >= 70:
        isbn = best_gb.get("isbn13") or isbn or best_gb.get("isbn10") or isbn
        if best_gb.get("isbn13"):
            isbn = best_gb["isbn13"]
        notes.append(f"Google Books ISBN {isbn}" if isbn else "Google Books match")
    else:
        ol_best, ol_score = _best_of(biblio["by_source"].get("Open Library", []))
        if ol_best and ol_score >= 70 and not isbn:
            isbn = ol_best.get("isbn", "")
    ctx["isbn"] = isbn

    result = run_providers("audiobook", book, cfg, ctx)
    providers, notes = result["hits"], notes + result["notes"]
    tried = tried + result["tried"]

    found = [p for p in providers if p["status"] in ("found", "link")]
    # ISBN-backed Amazon links are product pages, not proof of a Kindle
    # edition, so they don't confirm availability on their own.
    confirmed = [p for p in found if p["status"] == "found" and (p["confidence"] or 0) >= threshold]
    best_conf = max([p["confidence"] or 0 for p in confirmed], default=0)
    artwork = ""
    if best_gb:
        artwork = best_gb.get("artwork_url", "")
    artwork = artwork or next((p["artwork_url"] for p in providers if p.get("artwork_url")), "")
    primary = confirmed[0]["url"] if confirmed else ""
    if not primary:
        primary = next((p["url"] for p in providers if p["status"] == "found"), "")
    if not primary:
        primary = next((p["url"] for p in providers if p["name"] == "Audible"), "")
    explanation = {
        "query": f"{book.get('author','')} — {book['title']}",
        "sources_tried": tried, "source_won": (confirmed[0]["name"] if confirmed else ""),
        "base_score": best_conf, "agreement_bonus": 0, "year_bonus": 0,
        "episode_bonus": 0, "final_confidence": best_conf,
        "candidate_title": book["title"], "isbn": isbn, "asin": book.get("asin", ""),
        "notes": notes,
    }
    return {
        "providers": providers, "confirmed": [p["name"] for p in confirmed],
        "confidence": best_conf, "needs_review": not confirmed,
        "artwork_url": artwork, "primary_url": primary,
        "explanation": explanation, "isbn": isbn,
    }



# ---------------- Comics ----------------








def comicvine_search(series, number, api_key):
    if not api_key:
        return []
    cache_key = f"{normalise_title(series)}|{number}"

    def fetch():
        payload = http_json(
            "https://comicvine.gamespot.com/api/issues/",
            params={"api_key": api_key, "format": "json",
                    "filter": f"name:{series}", "resources": "issue", "limit": 5},
            headers={"User-Agent": "StreamCheck/2.1"},
        )
        return parse_comicvine_issues(payload) if payload is not None else None

    return PROVIDERS_CLIENT.cached("comicvine", cache_key, 86400 * 7, fetch)


def match_comic(meta, cfg):
    threshold = _cfg_int(cfg, "review_threshold", 70, 0, 100)
    query_title = " ".join(x for x in [
        meta.get("series", ""),
        (("#" + meta["number"]) if meta.get("number") else ""),
        meta.get("issue_title", ""),
    ] if x).strip()
    tried, notes = [], []
    isbn = meta.get("isbn", "")
    ctx = {"query_title": query_title, "isbn": isbn}
    biblio = resolve_bibliographic("comic", meta, cfg, ctx, tried, notes)
    google_scored = biblio["by_source"].get("Google Books", [])
    best_gb, best_gb_score = _best_of(google_scored)
    for cand, s in google_scored:
        if cand.get("isbn13") and s >= 70:
            isbn = isbn or cand["isbn13"]
    ctx["isbn"] = isbn
    ctx["biblio_best"] = best_gb
    ctx["biblio_score"] = best_gb_score

    result = run_providers("comic", meta, cfg, ctx)
    providers = result["hits"]
    tried = tried + result["tried"]
    notes = notes + result["notes"]

    confirmed = [p for p in providers if p["status"] == "found" and (p["confidence"] or 0) >= threshold]
    best_conf = max([p["confidence"] or 0 for p in confirmed], default=0)
    artwork = (best_gb.get("artwork_url", "") if best_gb and best_gb_score >= 60 else "")
    artwork = artwork or next((p["artwork_url"] for p in providers if p.get("artwork_url")), "")
    primary = next((p["url"] for p in providers if p["status"] == "found"), "")
    explanation = {
        "query": query_title, "sources_tried": tried,
        "source_won": confirmed[0]["name"] if confirmed else "",
        "base_score": best_conf, "agreement_bonus": 0, "year_bonus": 0,
        "episode_bonus": 0, "final_confidence": best_conf,
        "candidate_title": query_title, "isbn": isbn, "notes": notes,
    }
    return {
        "providers": providers, "confirmed": [p["name"] for p in confirmed],
        "confidence": best_conf, "needs_review": not confirmed,
        "artwork_url": artwork, "primary_url": primary,
        "explanation": explanation, "isbn": isbn,
    }



def _cfg_int(cfg, key, default, minimum=None, maximum=None):
    """int() for config values that must never crash a scan (bad API input)."""
    try:
        value = int(cfg.get(key, default))
    except (TypeError, ValueError):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _provider_fingerprint(cfg, kind):
    keys = {
        "music": ["use_spotify", "use_youtube_music", "use_deezer",
                  "use_apple_music", "use_musicbrainz", "spotify_market", "region",
                  "short_circuit_isrc"],
        "audiobook": ["check_audible", "check_spotify_audiobooks", "check_apple_books",
                      "check_google_books", "check_kindle", "check_kobo", "region"],
        "comic": ["check_kindle_comics", "check_google_play_books", "check_kobo_comics",
                  "check_google_books", "region"],
    }.get(kind, [])
    parts = [str(cfg.get(k, "")) for k in keys]
    parts.append("spotify" if cfg.get("spotify_client_id") else "nospotify")
    parts.append("ytapi" if cfg.get("youtube_api_key") else "noytapi")
    parts.append("cv" if cfg.get("comicvine_key") else "nocv")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _change_for(previous_names, names, cached):
    if previous_names is None:
        return "New this scan", True
    previous = set(previous_names or [])
    current = set(names or [])
    parts = []
    if sorted(current - previous):
        parts.append("Added: " + ", ".join(sorted(current - previous)))
    if sorted(previous - current):
        parts.append("Lost: " + ", ".join(sorted(previous - current)))
    return "; ".join(parts), False


def _base_library_row(filepath):
    now = datetime.now().isoformat(timespec="seconds")
    return {
        "filepath": filepath, "title": "", "matched": "", "type": "Music",
        "providers": "", "provider_names": [], "streaming_names": [],
        "rent_buy_names": [], "on_streaming": False, "url": "",
        "service_links": {}, "region": "GB", "overview": "",
        "poster_path": "", "artwork_url": "", "year": "", "rating": 0,
        "genres": [], "resolution": "", "codec": "", "season": None,
        "episodes": [], "tmdb_id": None, "match_confidence": 0,
        "needs_review": False, "runtime": 0, "certification": "",
        "director": "", "trailer_key": "", "collection": "",
        "file_size": 0, "watched": False, "play_count": 0, "last_watched": "",
        "server_item_id": "", "server_type": "",
        "first_seen": now, "last_seen": now, "change": "", "is_new": True,
        "cached": False, "source": "", "match_explanation": {},
        "duplicate": False, "duplicate_count": 1, "duplicate_best": True,
    }


def build_music_row(local, match, cfg, previous=None, cached=False):
    row = _base_library_row(local["filepath"])
    confirmed = match["confirmed"]
    providers = match["providers"]
    region = (cfg.get("spotify_market") or cfg.get("region") or "GB").upper()
    codec_label = local.get("audio_format", "")
    if local.get("bitrate"):
        codec_label = f"{codec_label} {round(local['bitrate'] / 1000)} kbps".strip()
    now = datetime.now().isoformat(timespec="seconds")
    previous_names = previous.get("provider_names") if previous else None
    change, is_new = _change_for(previous_names, confirmed, cached)
    row.update({
        "title": local.get("title", ""), "matched": local.get("title", ""),
        "type": "Music",
        "providers": (", ".join(confirmed) if confirmed
                      else "Not found on checked services"),
        "provider_names": confirmed, "streaming_names": confirmed,
        "on_streaming": bool(confirmed), "url": match["primary_url"],
        "service_links": {p["name"]: p["url"] for p in providers if p.get("url")},
        "region": region,
        "overview": " · ".join(x for x in [
            local.get("album", ""), str(local.get("year") or "")] if x),
        "artwork_url": match["artwork_url"], "preview_url": match["preview_url"],
        "year": str(local.get("year") or ""), "genres": [local["genre"]] if local.get("genre") else [],
        "codec": codec_label, "match_confidence": match["confidence"],
        "needs_review": match["needs_review"], "runtime": round((local.get("duration_sec") or 0) / 60),
        "duration_sec": int(local.get("duration_sec") or 0),
        "director": local.get("composer", ""),
        "collection": local.get("album", ""),
        "file_size": int(local.get("file_size") or 0),
        "artist": local.get("artist", ""), "album": local.get("album", ""),
        "album_artist": local.get("album_artist", ""), "composer": local.get("composer", ""),
        "track_no": int(local.get("track_no") or 0), "disc_no": int(local.get("disc_no") or 0),
        "genre": local.get("genre", ""), "genre_name": local.get("genre", ""),
        "isrc": local.get("isrc", ""), "bitrate": int(local.get("bitrate") or 0),
        "audio_format": local.get("audio_format", ""),
        "music_providers": providers, "musicbrainz_id": match["explanation"].get("musicbrainz_id", ""),
        "match_explanation": match["explanation"],
        "first_seen": previous.get("first_seen", now) if previous else now,
        "last_seen": now, "change": change, "is_new": is_new, "cached": cached,
    })
    return row


def build_audiobook_row(book, match, cfg, previous=None, cached=False):
    row = _base_library_row(book["filepath"])
    confirmed = match["confirmed"]
    providers = match["providers"]
    now = datetime.now().isoformat(timespec="seconds")
    previous_names = previous.get("provider_names") if previous else None
    change, is_new = _change_for(previous_names, confirmed, cached)
    formats = sorted({(m.get("audio_format") or "") for m in book.get("metas", []) if m.get("audio_format")})
    series_label = " ".join(x for x in [book.get("series", ""),
                                        (("#" + str(book["series_index"])) if book.get("series_index") else "")]
                            ).strip()
    row.update({
        "title": book["title"], "matched": book["title"], "type": "Audiobook",
        "providers": (", ".join(confirmed) if confirmed
                      else "Search links available — not confirmed"),
        "provider_names": confirmed, "streaming_names": confirmed,
        "on_streaming": bool(confirmed), "url": match["primary_url"],
        "service_links": {p["name"]: p["url"] for p in providers if p.get("url")},
        "region": (cfg.get("region") or "GB").upper(),
        "overview": book.get("description", ""),
        "artwork_url": match["artwork_url"],
        "year": str(book.get("year") or ""),
        "codec": ", ".join(formats), "match_confidence": match["confidence"],
        "needs_review": match["needs_review"],
        "runtime": round((book.get("duration_sec") or 0) / 60),
        "duration_sec": int(book.get("duration_sec") or 0),
        "director": book.get("narrator", ""), "collection": series_label,
        "file_size": int(book.get("file_size") or 0),
        "author": book.get("author", ""), "artist": book.get("author", ""),
        "narrator": book.get("narrator", ""), "series": book.get("series", ""),
        "series_index": str(book.get("series_index", "")),
        "publisher": book.get("publisher", ""),
        "isbn": match.get("isbn", book.get("isbn", "")), "asin": book.get("asin", ""),
        "chapters": int(book.get("chapters") or 0),
        "book_files": book.get("files", []),
        "chapter_gaps": chapter_gaps(book),
        "album": book["title"],
        "audio_providers": providers, "providers_list": providers,
        "match_explanation": match["explanation"],
        "first_seen": previous.get("first_seen", now) if previous else now,
        "last_seen": now, "change": change, "is_new": is_new, "cached": cached,
    })
    return row


def build_comic_row(meta, match, cfg, previous=None, cached=False):
    row = _base_library_row(meta["filepath"])
    confirmed = match["confirmed"]
    providers = match["providers"]
    title_label = meta.get("series", "Unknown series")
    if meta.get("number"):
        title_label += f" #{meta['number']}"
    if meta.get("issue_title"):
        title_label += f" — {meta['issue_title']}"
    now = datetime.now().isoformat(timespec="seconds")
    previous_names = previous.get("provider_names") if previous else None
    change, is_new = _change_for(previous_names, confirmed, cached)
    row.update({
        "title": title_label, "matched": title_label, "type": "Comic",
        "providers": (", ".join(confirmed) if confirmed
                      else "Search links available — not confirmed"),
        "provider_names": confirmed, "streaming_names": confirmed,
        "on_streaming": bool(confirmed), "url": match["primary_url"],
        "service_links": {p["name"]: p["url"] for p in providers if p.get("url")},
        "region": (cfg.get("region") or "GB").upper(),
        "artwork_url": match["artwork_url"],
        "year": str(meta.get("year") or ""),
        "genres": [meta["genre"]] if meta.get("genre") else [],
        "codec": meta.get("format", ""), "match_confidence": match["confidence"],
        "needs_review": match["needs_review"],
        "file_size": int(meta.get("file_size") or 0),
        "series": meta.get("series", ""), "number": str(meta.get("number", "")),
        "volume": int(meta.get("volume") or 0),
        "issue_title": meta.get("issue_title", ""),
        "writer": meta.get("writer", ""), "artist": meta.get("writer", ""),
        "penciller": meta.get("penciller", ""), "publisher": meta.get("publisher", ""),
        "isbn": match.get("isbn", meta.get("isbn", "")),
        "page_count": int(meta.get("page_count") or 0),
        "language": meta.get("language", ""),
        "comic_providers": providers, "providers_list": providers,
        "match_explanation": match["explanation"],
        "first_seen": previous.get("first_seen", now) if previous else now,
        "last_seen": now, "change": change, "is_new": is_new, "cached": cached,
    })
    return row


_FORMAT_RANK = {"FLAC": 6, "ALAC": 6, "WAV": 6, "M4B": 5, "AAC": 4, "OGG": 4,
                "OPUS": 4, "MP3": 3, "WMA": 2}


def _mark_library_duplicates(rows, kind):
    groups = {}
    for row in rows:
        if kind == "music":
            if row.get("isrc"):
                key = ("isrc", row["isrc"])
            else:
                key = ("track", normalise_title(row.get("artist", "")),
                       normalise_title(row.get("title", "")))
        elif kind == "audiobook":
            if row.get("asin"):
                key = ("asin", row["asin"])
            elif row.get("isbn"):
                key = ("isbn", row["isbn"])
            else:
                key = ("book", normalise_title(row.get("author", "")),
                       normalise_title(row.get("title", "")))
        else:
            if row.get("isbn"):
                key = ("isbn", row["isbn"])
            else:
                key = ("issue", normalise_title(row.get("series", "")),
                       str(row.get("number", "")), int(row.get("volume") or 0))
        groups.setdefault(key, []).append(row)

    def best_of(group):
        if kind == "music":
            return max(group, key=lambda r: (
                _FORMAT_RANK.get(str(r.get("audio_format", "")).upper(), 0),
                int(r.get("bitrate") or 0), int(r.get("file_size") or 0)))
        if kind == "audiobook":
            return max(group, key=lambda r: (
                int(r.get("duration_sec") or 0), int(r.get("chapters") or 0),
                int(r.get("file_size") or 0)))
        return max(group, key=lambda r: (
            int(r.get("page_count") or 0), int(r.get("file_size") or 0)))

    for group in groups.values():
        is_dup = len(group) > 1
        best = best_of(group) if is_dup else None
        for row in group:
            row["duplicate"] = is_dup
            row["duplicate_count"] = len(group)
            row["duplicate_best"] = (row is best) if is_dup else True


def _library_signature(paths):
    parts = []
    for path in paths:
        try:
            stat = os.stat(path)
            parts.append(f"{path}:{stat.st_size}:{stat.st_mtime_ns}")
        except OSError:
            parts.append(f"{path}:missing")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]


def _load_library_cache(kind):
    items = DB.load_items(kind)
    if items:
        return items
    try:
        with open(cache_path_for_kind(kind), "r", encoding="utf-8") as fh:
            legacy = json.load(fh)
        if not isinstance(legacy, dict):
            legacy = {}
    except (OSError, ValueError):
        legacy = {}
    if legacy:
        DB.import_legacy_items(kind, legacy)
    return legacy


def _save_library_cache(kind):
    try:
        DB.sync_items(kind, cache_for_kind(kind))
    except Exception as exc:  # a locked DB must not fail a completed scan
        add_error(f"Could not save {kind} cache: {exc}")


def process_music_file(path, cfg):
    PAUSE_EVENT.wait()
    if engine.cancel_event.is_set():
        return None
    fingerprint = _provider_fingerprint(cfg, "music")
    signature = engine._file_signature(path)
    cache = MUSIC_CACHE
    entry = cache.get(path)
    previous = entry.get("row") if isinstance(entry, dict) else None
    reusable = (
        isinstance(entry, dict) and entry.get("version") == MUSIC_CACHE_VERSION
        and entry.get("signature") == signature
        and entry.get("fingerprint") == fingerprint
        and isinstance(previous, dict)
    )
    if reusable:
        row = dict(previous)
        row.update({"cached": True, "is_new": False})
        return row
    local = Item("music", path, path, read_audio_metadata(path))
    match = match_music_track(local, cfg)
    row = build_music_row(local, match, cfg, previous if isinstance(previous, dict) else None)
    if signature is not None:
        cache[path] = {
            "version": MUSIC_CACHE_VERSION, "signature": signature,
            "fingerprint": fingerprint, "row": row,
        }
        _db_put("music", path, cache[path])
    return row


def process_audiobook_book(book, cfg):
    PAUSE_EVENT.wait()
    if engine.cancel_event.is_set():
        return None
    if not isinstance(book, Item):
        book = Item("audiobook", book.get("filepath", ""), book.get("filepath", ""), book, files=book.get("files"))
    fingerprint = _provider_fingerprint(cfg, "audiobook")
    signature = _library_signature(book["files"])
    cache = AUDIOBOOK_CACHE
    key = book["filepath"]
    entry = cache.get(key)
    previous = entry.get("row") if isinstance(entry, dict) else None
    reusable = (
        isinstance(entry, dict) and entry.get("version") == MUSIC_CACHE_VERSION
        and entry.get("signature") == signature
        and entry.get("fingerprint") == fingerprint
        and isinstance(previous, dict)
    )
    if reusable:
        row = dict(previous)
        row.update({"cached": True, "is_new": False})
        return row
    match = match_audiobook(book, cfg)
    row = build_audiobook_row(book, match, cfg, previous if isinstance(previous, dict) else None)
    cache[key] = {
        "version": MUSIC_CACHE_VERSION, "signature": signature,
        "fingerprint": fingerprint, "row": row,
    }
    _db_put("audiobook", key, cache[key])
    return row


def process_comic_file(path, cfg):
    PAUSE_EVENT.wait()
    if engine.cancel_event.is_set():
        return None
    fingerprint = _provider_fingerprint(cfg, "comic")
    signature = engine._file_signature(path)
    cache = COMIC_CACHE
    entry = cache.get(path)
    previous = entry.get("row") if isinstance(entry, dict) else None
    reusable = (
        isinstance(entry, dict) and entry.get("version") == MUSIC_CACHE_VERSION
        and entry.get("signature") == signature
        and entry.get("fingerprint") == fingerprint
        and isinstance(previous, dict)
    )
    if reusable:
        row = dict(previous)
        row.update({"cached": True, "is_new": False})
        return row
    meta = Item("comic", path, path, read_comic_metadata(path))
    match = match_comic(meta, cfg)
    row = build_comic_row(meta, match, cfg, previous if isinstance(previous, dict) else None)
    if signature is not None:
        cache[path] = {
            "version": MUSIC_CACHE_VERSION, "signature": signature,
            "fingerprint": fingerprint, "row": row,
        }
        _db_put("comic", path, cache[path])
    return row


def collect_server_audio(cfg):
    engine.server_config = cfg.get("server", {}) or {}
    source = cfg.get("source", "Folder")
    files = []
    if source == "Plex":
        base = engine.server_config.get("plex_url", "").rstrip("/")
        token = engine.server_config.get("plex_token", "").strip()
        if not base or not token:
            raise ValueError("Set the Plex URL and token in Server settings.")
        headers = {"X-Plex-Token": token, "Accept": "application/json"}
        response = engine._request_with_retry(f"{base}/library/sections", headers=headers)
        response.raise_for_status()
        wanted = engine.server_config.get("plex_section", "").strip().lower()
        for section in response.json().get("MediaContainer", {}).get("Directory", []):
            if section.get("type") not in ("artist", "album", "track"):
                continue
            if wanted and wanted not in section.get("title", "").lower():
                continue
            key = section.get("key")
            if not key:
                continue
            listing = engine._request_with_retry(
                f"{base}/library/sections/{key}/all?type=10", headers=headers)
            listing.raise_for_status()
            for item in listing.json().get("MediaContainer", {}).get("Metadata", []):
                for media in item.get("Media", []):
                    for part in media.get("Part", []):
                        path = part.get("file")
                        if path and os.path.splitext(path)[1].lower() in AUDIO_EXTENSIONS:
                            files.append(path)
    elif source == "Jellyfin":
        base = engine.server_config.get("jellyfin_url", "").rstrip("/")
        token = engine.server_config.get("jellyfin_token", "").strip()
        if not base or not token:
            raise ValueError("Set the Jellyfin URL and API key in Server settings.")
        response = engine._request_with_retry(
            f"{base}/Items",
            params={"api_key": token, "Recursive": "true",
                    "IncludeItemTypes": "Audio,AudioBook", "Fields": "Path"},
        )
        response.raise_for_status()
        for item in response.json().get("Items", []):
            path = item.get("Path")
            if path and os.path.splitext(path)[1].lower() in AUDIO_EXTENSIONS:
                files.append(path)
    return sorted(set(files))


def collect_library_files(cfg, kind):
    keywords = [
        word.strip().lower()
        for word in cfg.get("exclude_keywords", core.DEFAULT_EXCLUSIONS).split(",")
        if word.strip()
    ]
    source = cfg.get("source", "Folder")
    if kind in ("music", "audiobook") and source in ("Plex", "Jellyfin"):
        try:
            return collect_server_audio(cfg)
        except Exception as exc:
            raise ValueError(f"Server scan failed ({exc}). Use Folder source for this library.")
    if kind == "comic" and source in ("Plex", "Jellyfin"):
        raise ValueError("Comic libraries use the Folder source.")
    extensions = COMIC_EXTENSIONS if kind == "comic" else AUDIO_EXTENSIONS
    files = []
    for folder in _library_roots(cfg):
        for root, _dirs, names in os.walk(folder):
            for name in names:
                path = os.path.join(root, name)
                if os.path.splitext(name)[1].lower() in extensions:
                    folded = path.lower()
                    if not any(word in folded for word in keywords):
                        files.append(path)
                        if len(files) % 200 == 0:
                            _collect_progress(len(files), root)
    return sorted(set(files))


@dataclass
class LibraryAdapter:
    """Per-kind hooks for the unified scan pipeline.

    ``process(unit, cfg, index, total)`` turns one collected unit (a file
    path, or an audiobook ``Item``) into a result row; ``cached_rows``
    returns rows directly for offline mode, or ``None`` to use the normal
    process loop (video, whose engine handles offline itself).
    """

    kind: str
    collect: object
    process: object
    error_row: object
    mark_duplicates: object
    store: object
    save_cache: object
    load_cache: object
    prepare: object = field(default=lambda units, cfg: units)
    validate: object = field(default=lambda cfg: None)
    cached_rows: object = field(default=lambda cfg: None)


def _empty_match(item, exc):
    return {
        "providers": [], "confirmed": [], "confidence": 0, "needs_review": True,
        "artwork_url": "", "preview_url": "", "primary_url": "",
        "explanation": {
            "query": str(item.get("title", "")) if isinstance(item, dict) else "",
            "sources_tried": [], "source_won": "", "base_score": 0,
            "agreement_bonus": 0, "year_bonus": 0, "episode_bonus": 0,
            "final_confidence": 0, "candidate_title": "",
            "notes": [str(exc)],
        },
    }


def _library_error_row(kind, unit, cfg, exc):
    try:
        if kind == "music":
            item = unit if isinstance(unit, Item) else Item(
                "music", unit, unit, read_audio_metadata(unit))
            return build_music_row(item, _empty_match(item, exc), cfg)
        if kind == "audiobook":
            book = unit if isinstance(unit, dict) else {}
            item = unit if isinstance(unit, Item) else Item(
                "audiobook", book.get("filepath", ""), book.get("filepath", ""),
                book, files=book.get("files"))
            return build_audiobook_row(item, _empty_match(item, exc), cfg)
        if kind == "comic":
            item = unit if isinstance(unit, Item) else Item(
                "comic", unit, unit, read_comic_metadata(unit))
            return build_comic_row(item, _empty_match(item, exc), cfg)
    except Exception:
        pass
    path = unit.get("filepath", "") if isinstance(unit, dict) else str(unit)
    row = _base_library_row(path)
    row.update({"title": os.path.basename(path), "matched": os.path.basename(path),
                "type": kind.capitalize(), "providers": f"Error: {exc}",
                "needs_review": True})
    return row


def _cached_rows_for_kind(kind):
    rows = []
    for entry in cache_for_kind(kind).values():
        raw = entry.get("row") if isinstance(entry, dict) else None
        if isinstance(raw, dict):
            row = dict(raw)
            row.update({"cached": True, "is_new": False})
            rows.append(row)
    return rows


def _cache_reusable(entry, signature, fingerprint):
    return (
        isinstance(entry, dict)
        and entry.get("version") == MUSIC_CACHE_VERSION
        and entry.get("signature") == signature
        and entry.get("fingerprint") == fingerprint
        and isinstance(entry.get("row"), dict)
    )


def _audiobook_prepare(files, cfg):
    """Group chapter files into books, reading tags only for uncached books.

    Multi-file folders are grouped by directory; unchanged books (signature
    match in AUDIOBOOK_CACHE) skip metadata reads entirely.  Single files
    keep the album/ASIN grouping behaviour of group_audiobooks.
    """
    fingerprint = _provider_fingerprint(cfg, "audiobook")
    by_parent = {}
    for path in files:
        by_parent.setdefault(os.path.dirname(path), []).append(path)

    units = []
    uncached_singles = []
    for parent, group_files in by_parent.items():
        if len(group_files) >= 2:
            signature = _library_signature(group_files)
            entry = AUDIOBOOK_CACHE.get(parent)
            if _cache_reusable(entry, signature, fingerprint):
                units.append(Item(
                    "audiobook", parent, parent,
                    {"filepath": parent, "files": list(group_files), "metas": [],
                     "title": entry["row"].get("title", "")},
                    files=list(group_files)))
            else:
                metas = [read_audio_metadata(p) for p in group_files]
                units.extend(
                    Item("audiobook", b["filepath"], b["filepath"], b, files=b["files"])
                    for b in group_audiobooks(metas, cfg.get("folder", "")))
        else:
            path = group_files[0]
            signature = _library_signature([path])
            entry = AUDIOBOOK_CACHE.get(path)
            if _cache_reusable(entry, signature, fingerprint):
                units.append(Item(
                    "audiobook", path, path,
                    {"filepath": path, "files": [path], "metas": [],
                     "title": entry["row"].get("title", "")},
                    files=[path]))
            else:
                uncached_singles.append(path)

    if uncached_singles:
        metas = [read_audio_metadata(p) for p in uncached_singles]
        units.extend(
            Item("audiobook", b["filepath"], b["filepath"], b, files=b["files"])
            for b in group_audiobooks(metas, cfg.get("folder", "")))
    return units


def _reset_engine_caches(cfg):
    engine.server_item_ids = {}
    engine.server_watched = {}
    engine.server_guids = {}
    engine.auth_error_shown = False
    engine.enrich_details = bool(cfg.get("enrich_details", True))


def _video_load_cache(cfg):
    engine.scan_cache = load_video_cache()
    engine.search_cache = {}
    engine.provider_cache = {}
    engine.detail_cache = {}
    _reset_engine_caches(cfg)
    with NEGATIVE_LOCK:
        NEGATIVE_CACHE.clear()


def _library_load_cache(kind, cfg):
    cache = cache_for_kind(kind)
    cache.clear()
    cache.update(_load_library_cache(kind))
    _reset_engine_caches(cfg)
    engine.search_cache = {}
    engine.provider_cache = {}
    engine.detail_cache = {}


def _video_validate(cfg):
    if cfg.get("offline"):
        return None
    try:
        if not engine.validate_api_key(cfg.get("api_key", "")):
            return "TMDb rejected the API key."
    except requests.RequestException as exc:
        return f"Connection error: {exc}"
    return None


def _video_collect(cfg):
    if cfg.get("offline"):
        return sorted(engine.scan_cache.keys())
    return collect_files(cfg)


def tmdb_watch_hits_from_row(row):
    """Video streaming providers as unified provider hits (from TMDb data)."""
    links = row.get("service_links") or {}
    return [{
        "name": name, "url": links.get(name) or row.get("url", ""),
        "status": "found", "confidence": row.get("match_confidence", 0),
        "external_id": "", "artwork_url": "", "preview_url": "",
        "matched_title": row.get("matched", ""), "matched_artist": "",
    } for name in (row.get("streaming_names") or [])]


def _video_process(path, cfg, index, total):
    PAUSE_EVENT.wait()
    if engine.cancel_event.is_set():
        return None
    row = engine._process_file(
        path, index, total, cfg.get("api_key", ""),
        (cfg.get("region") or "GB").upper(), bool(cfg.get("offline", False)),
        cfg.get("source", "Folder"),
    )
    if row:
        explanation = EXPLANATIONS.get(path)
        if explanation:
            row["match_explanation"] = explanation
            entry = engine.scan_cache.get(path)
            if isinstance(entry, dict) and isinstance(entry.get("row"), dict):
                entry["row"]["match_explanation"] = explanation
        row["providers_list"] = tmdb_watch_hits_from_row(row)
        entry = engine.scan_cache.get(path)
        if isinstance(entry, dict):
            _db_put("video", path, entry)
    return row


def _video_error_row(path, cfg, exc):
    title, media_type, _year = engine.clean_media_filename(os.path.basename(path))
    return engine._make_row(
        path, title, media_type, None,
        engine._empty_provider_info(f"Error: {exc}", cfg.get("region", "GB")),
        region=cfg.get("region", "GB"),
    )


def _save_video_cache():
    try:
        DB.sync_items("video", engine.scan_cache)
    except Exception as exc:  # a locked DB must not fail a completed scan
        add_error(f"Could not save scan cache: {exc}")


def get_adapter(kind):
    if kind == "video":
        return LibraryAdapter(
            kind="video",
            collect=_video_collect,
            validate=_video_validate,
            process=_video_process,
            error_row=_video_error_row,
            mark_duplicates=lambda rows: engine._mark_duplicates(rows),
            store=lambda rows: set_rows_for_kind("video", rows),
            save_cache=_save_video_cache,
            load_cache=_video_load_cache,
        )
    process_fn = {
        "music": process_music_file,
        "audiobook": process_audiobook_book,
        "comic": process_comic_file,
    }[kind]
    return LibraryAdapter(
        kind=kind,
        collect=lambda cfg: collect_library_files(cfg, kind),
        prepare=_audiobook_prepare if kind == "audiobook" else (lambda u, c: u),
        process=lambda unit, cfg, i, t: process_fn(unit, cfg),
        error_row=lambda unit, cfg, exc: _library_error_row(kind, unit, cfg, exc),
        mark_duplicates=lambda rows: _mark_library_duplicates(rows, kind),
        store=lambda rows: set_rows_for_kind(kind, rows),
        save_cache=lambda: _save_library_cache(kind),
        load_cache=lambda cfg: _library_load_cache(kind, cfg),
        cached_rows=lambda cfg: _cached_rows_for_kind(kind),
    )


def scan_pipeline(adapter, cfg):
    """The one scan loop used by every library kind."""
    kind = adapter.kind
    with STATE_LOCK:
        STATE.update(
            scanning=True, paused=False, current=0, total=0, filename="",
            message="Scanning..." if kind == "video" else f"Scanning {kind} library...",
            started=datetime.now().isoformat(timespec="seconds"),
            finished=None, errors=[], source=cfg.get("source", "Folder"),
            services=[], results=0, library_kind=kind,
        )
    publish_state()
    PAUSE_EVENT.set()
    engine.cancel_event.clear()
    CURRENT_CFG["cfg"] = cfg
    try:
        adapter.load_cache(cfg)
        workers = _cfg_int(cfg, "workers", 4, 1, 16)
        if cfg.get("offline"):
            cached = adapter.cached_rows(cfg)
            if cached is not None:
                adapter.mark_duplicates(cached)
                adapter.store(cached)
                with STATE_LOCK:
                    STATE.update(
                        current=len(cached), total=len(cached), results=len(cached),
                        message=f"Loaded {len(cached)} cached {kind} title(s) (offline)")
                return

        error = adapter.validate(cfg)
        if error:
            with STATE_LOCK:
                STATE["message"] = error
            publish_state()
            return

        with STATE_LOCK:
            STATE["stage"] = "collect"
            STATE["message"] = "Collecting files…"
        publish_state()
        files = adapter.collect(cfg)
        held = _scan_hold_reason(kind, cfg, files)
        if held:
            with STATE_LOCK:
                STATE["held"] = held
                STATE["message"] = held["message"]
                STATE["stage"] = ""
            publish_state()
            return
        with STATE_LOCK:
            STATE["held"] = None
        _reconcile_moved_files(kind, files)
        with STATE_LOCK:
            STATE["stage"] = "prepare"
            STATE.update(
                current=len(files),
                message=f"Found {len(files)} file(s) — preparing…")
        publish_state()
        units = adapter.prepare(files, cfg)
        with STATE_LOCK:
            STATE["stage"] = "process"
        with STATE_LOCK:
            # current counted *found* files during collect; reset so the
            # process counter runs 0..len(units), never past the total.
            STATE.update(current=0, total=len(units),
                         message=f"Processing {len(units)} file(s)")
        publish_state()
        rows = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(adapter.process, unit, cfg, index, len(units)): unit
                for index, unit in enumerate(units, start=1)
            }
            for future in as_completed(futures):
                unit = futures[future]
                label = unit.get("filepath") if isinstance(unit, dict) else unit
                PAUSE_EVENT.wait()           # pause gate
                if engine.cancel_event.is_set():
                    break
                try:
                    row = future.result()
                    if row:
                        rows.append(row)
                except Exception as exc:
                    add_error(f"{os.path.basename(str(label))}: {exc}")
                    try:
                        rows.append(adapter.error_row(unit, cfg, exc))
                    except Exception:
                        pass
                with STATE_LOCK:
                    STATE["current"] += 1
                    STATE["filename"] = os.path.basename(str(label))
                    STATE["results"] = len(rows)
                publish_state("progress")

        if engine.cancel_event.is_set():
            # Keep the previous library intact: per-file cache entries were
            # already saved during processing, so a rescan resumes cheaply.
            with STATE_LOCK:
                STATE["message"] = (
                    f"Cancelled — scan stopped at {STATE['current']} of "
                    f"{STATE['total']}; previous results kept")
        else:
            adapter.mark_duplicates(rows)
            adapter.store(rows)
            adapter.save_cache()
            _take_snapshot(kind, rows, cfg)
            _fire_webhooks("scan_done", {"kind": kind, "count": len(rows)})
            if DB.list_wanted(kind):
                threading.Thread(target=_check_wanted_items,
                                 args=(kind, cfg), daemon=True).start()
            with STATE_LOCK:
                STATE["message"] = (
                    f"Done — {len(rows)} title(s)" if kind == "video"
                    else f"Done — {len(rows)} {kind} title(s)")
    except Exception as exc:
        add_error(f"Scan failed: {exc}")
        with STATE_LOCK:
            STATE["message"] = f"Scan failed: {exc}"
    finally:
        with STATE_LOCK:
            STATE["scanning"] = False
            STATE["paused"] = False
            STATE["finished"] = datetime.now().isoformat(timespec="seconds")
        publish_state("done")


def scan_library_worker(kind, cfg):
    scan_pipeline(get_adapter(kind), cfg)




# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------
def _collect_progress(found, folder):
    """Publish collect-stage progress so long folder walks are visible."""
    with STATE_LOCK:
        STATE.update(
            current=found, filename=os.path.basename(str(folder).rstrip("\\/")),
            message=f"Collecting files… {found} found")
    publish_state("progress")


def collect_files(cfg):
    source = cfg.get("source", "Folder")
    keywords = [
        word.strip().lower()
        for word in cfg.get("exclude_keywords", core.DEFAULT_EXCLUSIONS).split(",")
        if word.strip()
    ]
    engine.server_config = cfg.get("server", {})
    if source == "Plex":
        return engine.collect_plex_files(keywords)
    if source == "Jellyfin":
        return engine.collect_jellyfin_files(keywords)
    files = []
    for folder in _library_roots(cfg):
        for root, _dirs, names in os.walk(folder):
            for name in names:
                path = os.path.join(root, name)
                if os.path.splitext(name)[1].lower() in core.VIDEO_EXTENSIONS:
                    folded = path.lower()
                    if not any(word in folded for word in keywords):
                        files.append(path)
                        if len(files) % 200 == 0:
                            _collect_progress(len(files), root)
    return sorted(set(files))


def scan_worker(cfg):
    scan_pipeline(get_adapter(normalise_kind(cfg)), cfg)




_SCHEDULER_STATE = {"date": "", "started": False}


def should_run_schedule(cfg, now=None, last_date=None):
    """Pure due-check so the scheduler is testable without sleeping."""
    now = now or datetime.now()
    if not cfg.get("schedule_enabled"):
        return False
    try:
        hh, mm = (int(part) for part in str(cfg.get("schedule_time") or "03:00").split(":"))
    except (TypeError, ValueError):
        return False
    if (now.hour, now.minute) != (hh, mm):
        return False
    last = _SCHEDULER_STATE.get("date") if last_date is None else last_date
    return last != now.date().isoformat()


def should_run_verify(cfg, now=None, last_date=None):
    """Daily integrity check at the scheduled time (needs scheduling enabled)."""
    if not cfg.get("schedule_enabled") or not cfg.get("schedule_verify"):
        return False
    now = now or datetime.now()
    try:
        hh, mm = (int(part) for part in str(cfg.get("schedule_time") or "03:00").split(":"))
    except (TypeError, ValueError):
        return False
    if (now.hour, now.minute) != (hh, mm):
        return False
    last = _SCHEDULER_STATE.get("verify_date") if last_date is None else last_date
    return last != now.date().isoformat()


def next_schedule(cfg, now=None):
    if not cfg.get("schedule_enabled"):
        return ""
    now = now or datetime.now()
    try:
        hh, mm = (int(part) for part in str(cfg.get("schedule_time") or "03:00").split(":"))
        candidate = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    except (TypeError, ValueError):
        return ""
    if candidate <= now:
        candidate = candidate + timedelta(days=1)
    return candidate.strftime("%Y-%m-%d %H:%M")


def _scheduler_loop():
    while True:
        time.sleep(20)
        try:
            cfg = apply_env_secrets(load_config())
            if should_run_verify(cfg):
                _SCHEDULER_STATE["verify_date"] = datetime.now().date().isoformat()
                verify_kind = cfg.get("schedule_library") or cfg.get("library_kind") or "video"
                if verify_kind == "comic" or shutil_which("ffprobe"):
                    job = _new_job("verify", verify_kind, len(rows_for_kind(verify_kind)))
                    logger.info("Scheduled integrity check for %s starting", verify_kind)
                    threading.Thread(target=_run_job, args=(job,), daemon=True,
                                     name="streamcheck-scheduled-verify").start()
            if should_run_schedule(cfg):
                with STATE_LOCK:
                    scanning = bool(STATE.get("scanning"))
                if scanning:
                    continue
                _SCHEDULER_STATE["date"] = datetime.now().date().isoformat()
                scan_cfg = dict(cfg)
                scan_cfg["library_kind"] = (
                    cfg.get("schedule_library") or cfg.get("library_kind") or "video")
                logger.info("Scheduled %s scan starting", scan_cfg["library_kind"])
                threading.Thread(target=scan_worker, args=(scan_cfg,),
                                 daemon=True, name="streamcheck-scheduled-scan").start()
        except Exception as exc:  # scheduler must never die
            logger.error("Scheduler error: %s", exc)


def start_scheduler():
    if _SCHEDULER_STATE.get("started"):
        return
    _SCHEDULER_STATE["started"] = True
    threading.Thread(target=_scheduler_loop, daemon=True,
                     name="streamcheck-scheduler").start()


def restore_cached_results():
    rows = []
    for path, entry in engine.scan_cache.items():
        raw = entry.get("row")
        if not isinstance(raw, dict):
            continue
        title, media_type, _year = engine.clean_media_filename(os.path.basename(path))
        row = engine._normalise_cached_row(
            dict(raw), path, title, media_type, entry.get("region", "GB")
        )
        row["cached"] = True
        row["is_new"] = False
        row["change"] = raw.get("change", "")
        engine._refresh_service_links(row)
        rows.append(row)
    engine.all_results = rows
    engine._mark_duplicates()
    for kind in ("music", "audiobook", "comic"):
        cache = cache_for_kind(kind)
        cache.clear()
        cache.update(_load_library_cache(kind))
        kind_rows = []
        for _path, entry in cache.items():
            raw = entry.get("row") if isinstance(entry, dict) else None
            if isinstance(raw, dict):
                row = dict(raw)
                row.update({"cached": True, "is_new": False})
                kind_rows.append(row)
        _mark_library_duplicates(kind_rows, kind)
        set_rows_for_kind(kind, kind_rows)
    with STATE_LOCK:
        STATE["results"] = len(rows)
        STATE["services"] = all_services()


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
DECISION_BUCKETS = ("safe_to_delete", "rent_or_buy", "keep_local",
                    "needs_review", "error")


def decision_key(row):
    """Stable per-item key for persisted user decisions.

    Keyed by absolute path + size (the fingerprint available on every row);
    folder renames keep the size component stable enough for triage memory
    in the common case, and decisions can be re-applied after a rescan.
    """
    raw = f"{row.get('filepath','')}|{int(row.get('file_size') or 0)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _row_is_error(row):
    providers = str(row.get("providers") or "")
    # Zero-byte scanned files are damaged downloads, never Safe to Delete.
    return bool(row.get("scan_error")) or row.get("file_size") == 0 or providers.startswith(
        ("Error", "TMDb error", "Network error"))


def _library_roots(cfg):
    roots = [str(p).strip() for p in (cfg.get("folders") or []) if str(p).strip()]
    if not roots and cfg.get("folder"):
        roots = [p.strip() for p in str(cfg["folder"]).split(";") if p.strip()]
    return roots


def _scan_hold_reason(kind, cfg, files):
    """Stop a scan before it replaces the library when a drive is offline or
    the scan found far fewer files than the library holds."""
    if cfg.get("source", "Folder") == "Folder":
        missing = [root for root in _library_roots(cfg) if not os.path.isdir(root)]
        if missing:
            return {
                "reason": "root", "found": len(files),
                "previous": len(rows_for_kind(kind)),
                "message": ("Not connected: " + "; ".join(missing)
                            + ". Scan stopped and the previous library was kept. "
                            "Reconnect the drive and scan again."),
            }
    previous = len(rows_for_kind(kind))
    if (not cfg.get("accept_shrink") and previous >= SHRINK_MIN_ROWS
            and len(files) < previous * SHRINK_RATIO):
        return {
            "reason": "shrink", "found": len(files), "previous": previous,
            "message": (f"Scan found {len(files)} file(s) but the library holds "
                        f"{previous}. Previous results were kept. Scan again and "
                        "accept the smaller library if the drop is intended."),
        }
    return None


def _reconcile_moved_files(kind, collected):
    """Carry cache entries + decisions to a new path when a file moved
    (same basename + size, old path gone). Prevents duplicate churn."""
    try:
        cache = cache_for_kind(kind)
        collected_set = {os.path.normpath(p) for p in collected}
        index = {}
        for old_path, entry in list(cache.items()):
            old_row = entry.get("row") if isinstance(entry, dict) else None
            if not isinstance(old_row, dict):
                continue
            size = int(old_row.get("file_size") or 0)
            if size > 0:
                key = (os.path.basename(old_path).lower(), size)
                index.setdefault(key, []).append(old_path)
        for path in collected:
            if path in cache:
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            key = (os.path.basename(path).lower(), size)
            candidates = [p for p in index.get(key, [])
                          if os.path.normpath(p) not in collected_set and p != path]
            if len(candidates) != 1:
                continue
            old_path = candidates[0]
            entry = cache.pop(old_path)
            old_row = dict(entry.get("row") or {})
            new_row = dict(old_row)
            new_row["filepath"] = path
            entry = dict(entry)
            entry["row"] = new_row
            cache[path] = entry
            DB.put_item(kind, path, entry)
            DB.delete_item(kind, old_path)
            decision = DB.get_decision(kind, decision_key(old_row))
            if decision:
                DB.put_decision(kind, decision_key(new_row), decision)
                DB.delete_decision(kind, decision_key(old_row))
    except Exception as exc:
        add_error(f"Moved-file reconciliation failed: {exc}")


def _take_snapshot(kind, rows, cfg):
    try:
        enriched = enrich_rows(list(rows), kind, cfg)
        data = {}
        total = 0
        for r in enriched:
            path = r.get("filepath")
            if not path:
                continue
            size = int(r.get("file_size") or 0)
            total += size
            data[path] = {
                "providers": sorted({provider_group(n) for n in _row_streaming_names(r)}),
                "decision": r.get("decision"),
                "size": size,
            }
        DB.put_snapshot(kind, {
            "taken_at": datetime.now().isoformat(timespec="seconds"),
            "count": len(data), "bytes": total, "files": data})
    except Exception as exc:
        add_error(f"Availability snapshot failed: {exc}")


def _resolution_rank(value):
    text = str(value or "").lower()
    if "2160" in text or "4k" in text:
        return 6
    if "1440" in text:
        return 5
    if "1080" in text:
        return 4
    if "720" in text:
        return 3
    if "576" in text:
        return 2
    if "480" in text:
        return 1
    return 0


def _is_upgrade_candidate(row, kind, cfg):
    gate_res = str((cfg or {}).get("upgrade_min_resolution") or "")
    gate_br = int((cfg or {}).get("upgrade_min_bitrate_kbps") or 0)
    if kind == "video" and gate_res:
        rank = _resolution_rank(row.get("resolution") or row.get("probed_resolution"))
        return 0 < rank < _resolution_rank(gate_res)
    if kind in ("music", "audiobook") and gate_br:
        bps = _row_bitrate_bps(row)
        return 0 < bps < gate_br * 1000
    return False


def _watch_reference(row):
    for key in ("last_watched", "first_seen"):
        text = str(row.get(key) or "")[:10]
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            continue
    return None


def _is_unwatched(row):
    return not row.get("watched") and not int(row.get("play_count") or 0)


def _is_stale_unwatched(row):
    if not _is_unwatched(row):
        return False
    ref = _watch_reference(row)
    return ref is not None and (datetime.now() - ref).days > 3 * 365


_ORPHAN_CACHE = {"at": 0.0, "kind": None, "paths": set(), "computing": False}


def _orphan_paths(kind, rows, force=False):
    """Missing-file paths for a library. Statting 15k network files takes
    ~30s, so results are cached (5 min) and refreshed in the background;
    report/rail callers get the stale answer instantly (ready=False)."""
    now = time.time()
    cache = _ORPHAN_CACHE
    fresh = cache["kind"] == kind and now - cache["at"] < 300
    if fresh and not force:
        return cache["paths"], True
    if force:
        paths = {r["filepath"] for r in rows
                 if r.get("filepath") and not os.path.exists(r["filepath"])}
        cache.update(at=time.time(), kind=kind, paths=paths, computing=False)
        return paths, True
    if cache["computing"] and cache["kind"] == kind:
        return cache["paths"], False

    def _bg():
        try:
            paths = {r["filepath"] for r in rows
                     if r.get("filepath") and not os.path.exists(r["filepath"])}
            cache.update(at=time.time(), kind=kind, paths=paths, computing=False)
        except Exception:
            cache["computing"] = False

    cache.update(kind=kind, computing=True)
    threading.Thread(target=_bg, daemon=True).start()
    return cache["paths"], False


def _previous_snapshot_files(kind):
    snaps = DB.load_snapshots(kind)
    if len(snaps) < 2:
        return None
    return snaps[1].get("files") or {}


def _row_availability_changed(row, kind, previous_files):
    current = previous_files.get(row.get("filepath") or "")
    if current is None:
        return True
    providers = sorted({provider_group(n) for n in _row_streaming_names(row)})
    return providers != (current.get("providers") or []) or \
        row.get("decision") != current.get("decision")


def _quality_warning(row):
    haystack = f"{row.get('filepath','')} {row.get('title','')} {row.get('matched','')}".lower()
    if any(word in haystack for word in (
            "extended", "directors cut", "director's cut", "remastered",
            "unrated", "special edition")):
        return "Special edition locally — the streaming version may differ"
    probed = float(row.get("probed_duration_sec") or 0)
    theatrical = float(row.get("runtime") or 0) * 60
    if probed > 0 and theatrical > 0:
        diff = abs(probed - theatrical)
        if diff > 180 and diff / theatrical > 0.08:
            return (f"Local runtime differs from the streaming cut by ~"
                    f"{round(diff / 60)} min — may be a different edition")
    if str(row.get("audio_format") or "").upper() == "FLAC":
        return "Lossless FLAC locally — streaming audio may be lossy"
    if str(row.get("resolution") or "") == "4K":
        return "Local 4K — streaming quality may be lower; check before deleting"
    return ""


def classify_row(row, cfg, decision=None):
    """Deterministic DecisionBucket for one enriched row.

    Priority: Error -> Needs Review (unless user-confirmed) -> Safe to
    Delete (subscribed streaming) -> Rent/Buy only -> Keep Local.
    Unsubscribed-only streaming never counts as Safe to Delete when
    ``subscriptions_only`` is on and a subscription list exists.
    """
    decision = decision or {}
    threshold = _cfg_int(cfg, "review_threshold", 70, 0, 100)
    if _row_is_error(row):
        bucket = "error"
    elif decision.get("rejected") and str(row.get("tmdb_id") or "") in [
            str(x) for x in decision.get("rejected", [])]:
        bucket = "needs_review"
    elif not decision.get("confirmed") and (
            row.get("needs_review")
            or (row.get("matched") and int(row.get("match_confidence") or 0) < threshold)):
        bucket = "needs_review"
    elif decision.get("locked"):
        bucket = "keep_local"
    else:
        streaming = list(row.get("streaming_names") or [])
        rent_buy = list(row.get("rent_buy_names") or [])
        subs = [str(s) for s in (cfg.get("my_subscriptions") or [])]
        subs_only = bool(cfg.get("subscriptions_only")) and bool(subs)
        grouped_subs = {provider_group(s) for s in subs}
        usable = ([n for n in streaming if provider_group(n) in grouped_subs]
                  if subs_only else streaming)
        if usable:
            bucket = "safe_to_delete"
        elif rent_buy:
            bucket = "rent_or_buy"
        else:
            bucket = "keep_local"
    last_seen = row.get("last_seen") or ""
    stale = False
    try:
        seen = datetime.fromisoformat(str(last_seen))
        stale = (datetime.now() - seen).days > 30
    except (TypeError, ValueError):
        stale = False
    return {
        "decision": bucket,
        "quality_warning": _quality_warning(row) if bucket == "safe_to_delete" else "",
        "last_checked_at": last_seen,
        "stale": stale,
    }


def enrich_rows(rows, kind, cfg=None):
    """Attach decision/quality/stale fields + persisted user decisions."""
    cfg = cfg if cfg is not None else apply_env_secrets(load_config())
    decisions = {}
    try:
        decisions = DB.load_decisions(kind)
    except Exception:
        decisions = {}
    for row in rows:
        key = decision_key(row)
        decision = decisions.get(key) or {}
        info = classify_row(row, cfg, decision)
        row.update(info)
        row["decision_key"] = key
        row["user_locked"] = bool(decision.get("locked"))
        row["rejected_candidate_ids"] = list(decision.get("rejected") or [])
    # Recompute duplicate flags against the current row set so rows loaded
    # from older caches (flag-less) and post-scan rows are always correct.
    if kind == "video":
        engine._mark_duplicates(rows)
    else:
        _mark_library_duplicates(rows, kind)
    return rows


PROVIDER_GROUPS = {
    "netflix standard with ads": "Netflix",
    "netflix basic with ads": "Netflix",
    "netflix with ads": "Netflix",
    "amazon prime video with ads": "Prime Video",
    "prime video with ads": "Prime Video",
    "amazon prime video": "Prime Video",
    "amazon video": "Prime Video",
    "prime video": "Prime Video",
    "disney plus": "Disney+",
    "hbo max": "Max",
    "apple tv plus": "Apple TV+",
    "itv hub": "ITVX",
    "all 4": "Channel 4",
}


def provider_group(name):
    """Canonical provider name grouping ad-tier variants of one service."""
    text = str(name or "").strip()
    key = text.lower()
    for suffix in (" standard with ads", " basic with ads",
                   " free with ads", " with ads"):
        if key.endswith(suffix):
            key = key[: -len(suffix)]
            return PROVIDER_GROUPS.get(key, key.title())
    return PROVIDER_GROUPS.get(key, text)


def _row_streaming_names(row):
    """Providers this row actually streams on (not rent/buy/store listings)."""
    names = set(row.get("streaming_names") or [])
    for key in ("music_providers", "audio_providers",
                "comic_providers", "providers_list"):
        for hit in row.get(key) or []:
            if isinstance(hit, dict) and hit.get("name") and hit.get("status") == "found":
                names.add(hit["name"])
    return names


def _codec_base(value):
    """Codec label without embedded bitrate ('MP3 192 kbps' -> 'MP3')."""
    return re.sub(r"\s+\d+\s*kbps$", "", str(value or "").strip(),
                  flags=re.IGNORECASE).strip().upper()


def requested_kind():
    kind = (request.args.get("library") or "").lower()
    return kind if kind in LIBRARY_KINDS else "video"


def filtered_rows(kind=None):
    lib_kind = kind or requested_kind()
    rows = enrich_rows(list(rows_for_kind(lib_kind)), lib_kind)
    q = request.args
    search = (q.get("search") or "").strip().lower()
    kind = q.get("type") or core.ALL_TYPES
    service = q.get("service") or core.ALL_SERVICES
    streaming = q.get("streaming")
    review = q.get("review")
    dup = q.get("duplicates")
    queue = q.get("queue") or q.get("decision") or ""
    if search:
        rows = [r for r in rows if search in " ".join(
            str(r.get(k, "")) for k in
            ("title", "matched", "providers", "filepath", "genres", "resolution", "codec",
             "artist", "album", "author", "narrator", "series", "writer", "publisher",
             "genre", "isrc", "isbn", "decision")
        ).lower()]
    if kind != core.ALL_TYPES:
        rows = [r for r in rows if r.get("type") == kind]
    if service != core.ALL_SERVICES:
        wanted = provider_group(service)
        rows = [r for r in rows
                if wanted in {provider_group(n) for n in _row_streaming_names(r)}]
    codec_q = (q.get("codec") or "").strip()
    if codec_q and codec_q.lower() != "all":
        rows = [r for r in rows if _codec_base(r.get("codec")) == codec_q.upper()]
    if streaming == "1":
        rows = [r for r in rows if r.get("on_streaming")]
    if streaming == "0":
        rows = [r for r in rows if not r.get("on_streaming")]
    if review == "1":
        rows = [r for r in rows if r.get("needs_review")]
    if dup == "1" or queue == "duplicates":
        rows = [r for r in rows if r.get("duplicate")]
    if queue == "review":
        rows = [r for r in rows if r.get("decision") == "needs_review"]
    elif queue == "errors":
        rows = [r for r in rows if r.get("decision") == "error"]
    elif queue == "changes":
        previous = _previous_snapshot_files(lib_kind)
        rows = ([] if previous is None else
                [r for r in rows if _row_availability_changed(r, lib_kind, previous)])
    elif queue == "upgrades":
        gate_cfg = apply_env_secrets(load_config())
        rows = [r for r in rows if _is_upgrade_candidate(r, lib_kind, gate_cfg)]
    elif queue == "orphans":
        missing, _ready = _orphan_paths(lib_kind, rows, force=True)
        rows = [r for r in rows if r.get("filepath") in missing]
    elif queue == "unwatched":
        rows = ([r for r in rows if _is_unwatched(r)]
                if lib_kind == "video" else [])
    elif queue == "stale_unwatched":
        rows = ([r for r in rows if _is_stale_unwatched(r)]
                if lib_kind == "video" else [])
    elif queue in DECISION_BUCKETS:
        rows = [r for r in rows if r.get("decision") == queue]
    sort_key = q.get("sort") or ""
    allowed_sorts = {
        "matched", "title", "type", "providers", "resolution", "codec", "change",
        "artist", "album", "author", "series", "publisher", "filepath",
        "duration_sec", "page_count", "year", "file_size", "first_seen",
        "match_confidence", "decision", "play_count",
    }
    if sort_key in allowed_sorts:
        numeric = sort_key in ("duration_sec", "page_count", "year", "file_size", "match_confidence", "play_count")

        def _sort_value(row):
            value = row.get(sort_key)
            if numeric:
                try:
                    return (value is None, float(value or 0))
                except (TypeError, ValueError):
                    return (True, 0.0)
            return (value is None, str(value or "").lower())

        rows = sorted(rows, key=_sort_value, reverse=(q.get("dir") == "-1"))
    return rows


def all_services(rows=None):
    """Streaming services present in rows (grouped), for filter dropdowns."""
    names = set()
    for row in (rows if rows is not None else engine.all_results):
        names.update(_row_streaming_names(row))
    grouped = {provider_group(n) for n in names if n}
    return sorted(grouped)


def grouped_data(kind, cfg=None):
    cfg = cfg if cfg is not None else apply_env_secrets(load_config())
    rows = enrich_rows(list(rows_for_kind(kind)), kind, cfg)
    groups = {}
    for row in rows:
        if kind == "music":
            title = row.get("album") or row.get("collection") or "Unknown album"
            subtitle = row.get("artist", "")
            key = (normalise_title(subtitle), normalise_title(title))
        elif kind == "comic":
            title = row.get("series") or "Unknown series"
            subtitle = row.get("publisher", "")
            key = (normalise_title(title),)
        elif kind == "audiobook":
            title = row.get("author") or "Unknown author"
            subtitle = row.get("series", "")
            key = (normalise_title(title),)
        else:  # video: one group per show/film title
            title = (row.get("matched") or row.get("title") or "").strip() \
                or os.path.basename(row.get("filepath", ""))
            subtitle = ""
            key = (row.get("type", ""), title.lower())
        group = groups.setdefault(key, {
            "title": title, "subtitle": subtitle, "type": row.get("type", ""),
            "rows": [], "providers": set(), "streaming": False,
            "years": set(), "volumes": set(), "duration_sec": 0,
            "seasons_set": set(), "episodes_set": set(),
            "tmdb_id": row.get("tmdb_id"),
        })
        group["rows"].append(row)
        group["providers"].update(row.get("streaming_names") or [])
        if row.get("on_streaming"):
            group["streaming"] = True
        if row.get("year"):
            group["years"].add(str(row["year"]))
        if row.get("volume"):
            group["volumes"].add(int(row["volume"]))
        if kind == "video":
            if row.get("season") is not None:
                group["seasons_set"].add(row["season"])
            for ep in row.get("episodes", []):
                group["episodes_set"].add((row.get("season"), ep))
            if not group.get("tmdb_id") and row.get("tmdb_id"):
                group["tmdb_id"] = row["tmdb_id"]
        group["duration_sec"] += int(row.get("duration_sec") or 0)
    out = []
    for group in groups.values():
        years = sorted(group["years"])
        buckets = [r.get("decision", "keep_local") for r in group["rows"]]
        safe_count = buckets.count("safe_to_delete")
        rent_count = buckets.count("rent_or_buy")
        if "error" in buckets:
            rollup = "Error"
        elif "needs_review" in buckets:
            rollup = "Needs Review"
        elif safe_count == len(buckets) and buckets:
            rollup = "100% Streaming"
        elif safe_count or rent_count:
            rollup = f"Partial {safe_count}/{len(buckets)}"
        else:
            rollup = "Local Only"
        out.append({
            "title": group["title"], "subtitle": group["subtitle"],
            "type": group["type"], "files": len(group["rows"]),
            "count_label": {"music": "tracks", "comic": "issues",
                            "audiobook": "books"}.get(kind, "files"),
            "seasons": (sorted(s for s in group["seasons_set"] if s)
                        if kind == "video" else sorted(group["volumes"])),
            "years": years,
            "episodes": (len(group["episodes_set"]) if kind == "video"
                         else sum(int(r.get("chapters") or 0) for r in group["rows"])
                         if kind == "audiobook" else len(group["rows"])),
            "duration_hours": round(group["duration_sec"] / 3600, 1) if kind in ("music", "audiobook") else 0,
            "rollup_status": rollup,
            "bytes": sum(int(r.get("file_size") or 0) for r in group["rows"]),
            "streaming": group["streaming"],
            "providers": sorted(group["providers"]),
            "tmdb_id": group.get("tmdb_id"),
            "owned": ([r.get("title", "") for r in group["rows"]]
                      if kind == "music" else
                      [f"S{int(s):02d}E{int(e):02d}" for s, e in sorted(
                          pair for pair in group["episodes_set"] if pair[0])]
                      if kind == "video" else []),
            "albums": sorted({r.get("album", "") for r in group["rows"] if r.get("album")}),
        })
    return sorted(out, key=lambda g: -g["files"])


def health_data(kind="video"):
    rows = rows_for_kind(kind)
    total = len(rows)
    groups = {}
    for r in rows:
        if r.get("duplicate"):
            key = r.get("tmdb_id") or r.get("matched") or r.get("title")
            groups.setdefault(key, []).append(r)
    reclaim = 0
    for grp in groups.values():
        if kind == "video":
            best = max(grp, key=lambda r: (
                {"4K": 4, "1080p": 3, "720p": 2, "480p": 1}.get(r.get("resolution", ""), 0),
                r.get("file_size", 0),
            ))
        elif kind == "music":
            best = max(grp, key=lambda r: (
                _FORMAT_RANK.get(str(r.get("audio_format", "")).upper(), 0),
                int(r.get("bitrate") or 0), int(r.get("file_size") or 0)))
        elif kind == "audiobook":
            best = max(grp, key=lambda r: (
                int(r.get("duration_sec") or 0), int(r.get("file_size") or 0)))
        else:
            best = max(grp, key=lambda r: (
                int(r.get("page_count") or 0), int(r.get("file_size") or 0)))
        for r in grp:
            if r is not best:
                reclaim += r.get("file_size", 0) or 0
    try:
        age = datetime.fromtimestamp(os.path.getmtime(DB.db_path)).strftime("%Y-%m-%d %H:%M")
    except OSError:
        age = "n/a"
    streaming = sum(1 for r in rows if r.get("on_streaming"))
    unmatched = sum(1 for r in rows if not r.get("matched"))
    if kind == "music":
        res = dict(Counter(r.get("audio_format") or "Unknown" for r in rows))
        codec = dict(Counter(r.get("codec") or "Unknown" for r in rows))
        cert = dict(Counter(r.get("genre") or "Unknown" for r in rows))
        res_label, codec_label, cert_label = "FORMAT MIX", "QUALITY MIX", "GENRE MIX"
        hours = sum(int(r.get("duration_sec") or 0) for r in rows) / 3600
        cache_entries = len(MUSIC_CACHE)
        cache_version = MUSIC_CACHE_VERSION
    elif kind == "audiobook":
        res = dict(Counter(r.get("codec") or "Unknown" for r in rows))
        codec = dict(Counter(r.get("publisher") or "Unknown" for r in rows))
        cert = dict(Counter(r.get("narrator") or "Unknown" for r in rows))
        res_label, codec_label, cert_label = "FORMAT MIX", "PUBLISHER MIX", "NARRATOR MIX"
        hours = sum(int(r.get("duration_sec") or 0) for r in rows) / 3600
        cache_entries = len(AUDIOBOOK_CACHE)
        cache_version = MUSIC_CACHE_VERSION
    elif kind == "comic":
        res = dict(Counter(r.get("codec") or "Unknown" for r in rows))
        codec = dict(Counter(r.get("publisher") or "Unknown" for r in rows))
        cert = dict(Counter(r.get("writer") or "Unknown" for r in rows))
        res_label, codec_label, cert_label = "FORMAT MIX", "PUBLISHER MIX", "WRITER MIX"
        hours = sum(int(r.get("page_count") or 0) for r in rows) / 60
        cache_entries = len(COMIC_CACHE)
        cache_version = MUSIC_CACHE_VERSION
    else:
        res = dict(Counter(r.get("resolution") or "Unknown" for r in rows))
        codec = dict(Counter(r.get("codec") or "Unknown" for r in rows))
        cert = dict(Counter(r.get("certification") or "Unrated" for r in rows))
        res_label, codec_label, cert_label = "RESOLUTION MIX", "CODEC MIX", "CERTIFICATION MIX"
        hours = sum(r.get("runtime", 0) or 0 for r in rows) / 60
        cache_entries = len(engine.scan_cache)
        cache_version = core.CACHE_VERSION
    enrich_rows(rows, kind, apply_env_secrets(load_config()))
    bucket_summary = {
        bucket: {
            "count": sum(1 for r in rows if r.get("decision") == bucket),
            "bytes": sum(int(r.get("file_size") or 0) for r in rows
                         if r.get("decision") == bucket),
        }
        for bucket in DECISION_BUCKETS
    }
    confidences = [int(r.get("match_confidence") or 0) for r in rows]
    confidence_hist = {
        "<50": sum(1 for c in confidences if c < 50),
        "50-69": sum(1 for c in confidences if 50 <= c < 70),
        "70-84": sum(1 for c in confidences if 70 <= c < 85),
        "85-94": sum(1 for c in confidences if 85 <= c < 95),
        "95-100": sum(1 for c in confidences if c >= 95),
    }
    return {
        "kind": kind, "total": total, "streaming": streaming, "unmatched": unmatched,
        "confidence": confidence_hist,
        "buckets": bucket_summary,
        "reclaimable_bytes": bucket_summary["safe_to_delete"]["bytes"],
        "review": sum(1 for r in rows if r.get("needs_review")),
        "duplicates": sum(1 for r in rows if r.get("duplicate")),
        "groups": len(groups), "reclaim_gb": reclaim / 1024 ** 3,
        "size_gb": sum(r.get("file_size", 0) or 0 for r in rows) / 1024 ** 3,
        "hours": hours,
        "res": res, "codec": codec, "cert": cert,
        "res_label": res_label, "codec_label": codec_label, "cert_label": cert_label,
        "cache_age": age, "cache_entries": cache_entries,
        "cache_version": cache_version,
        "quarantine": tools.quarantine_status(_quarantine_root(), _retention_days()),
    }


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
@app.before_request
def check_token():
    if not TOKEN:
        return None
    if request.path in ("/api/login", "/api/logout"):
        return None
    via_header = request.headers.get("X-Auth-Token") == TOKEN
    via_query = request.args.get("token") == TOKEN
    via_cookie = request.cookies.get("sc_token") == TOKEN
    if via_header or via_query:
        return None
    if via_cookie:
        # Browser cookie auth: state-changing requests must carry our custom
        # header (cross-site forgeries cannot set it without CORS/preflight).
        if request.method == "POST" and \
                request.headers.get("X-Requested-With") != "fetch":
            return jsonify({"ok": False, "message": "Missing X-Requested-With header"}), 403
        return None
    if request.path == "/":
        return "Unauthorized — open with ?token=YOUR_TOKEN", 401
    return jsonify({"ok": False, "message": "Unauthorized"}), 401


@app.route("/api/login", methods=["POST"])
def login():
    if not TOKEN:
        return jsonify({"ok": True, "message": "No token configured."})
    data = request.get_json(silent=True) or {}
    if str(data.get("token") or "") == TOKEN:
        response = jsonify({"ok": True, "message": "Logged in."})
        response.set_cookie("sc_token", TOKEN, httponly=True, samesite="Lax")
        return response
    return jsonify({"ok": False, "message": "Incorrect token."}), 401


@app.route("/api/logout", methods=["POST"])
def logout():
    response = jsonify({"ok": True, "message": "Logged out."})
    response.set_cookie("sc_token", "", expires=0, httponly=True, samesite="Lax")
    return response


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    response = make_response(render_template("index.html"))
    if TOKEN and request.args.get("token") == TOKEN:
        response.set_cookie("sc_token", TOKEN, httponly=True, samesite="Lax")
    return response


@app.route("/favicon.ico")
def favicon():
    return Response(status=204)


@app.route("/api/events")
def events():
    client = HUB.subscribe()

    @stream_with_context
    def generate():
        try:
            while True:
                try:
                    event, payload = client.get(timeout=10)
                    yield f"event: {event}\ndata: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            HUB.unsubscribe(client)

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/status")
def status():
    with STATE_LOCK:
        payload = dict(STATE)
        payload["errors"] = list(STATE["errors"][-40:])
    services_kind = request.args.get("library")
    if services_kind not in LIBRARY_KINDS:
        services_kind = payload.get("library_kind", "video")
    payload["next_schedule"] = next_schedule(apply_env_secrets(load_config()))
    payload.update(_status_extras())
    # After extras (which carry the scan-kind services) so a ?library=
    # request always wins, and tell the client which library they belong to.
    payload["services"] = all_services(rows_for_kind(services_kind))
    payload["services_kind"] = services_kind
    return jsonify(payload)


@app.route("/api/config")
def get_config():
    cfg = Settings.from_dict(load_config()).to_dict()
    flags = env_secret_flags()
    for key, enabled in flags.items():
        if enabled:
            cfg[key] = ""
    cfg["env_secrets"] = flags
    return jsonify(cfg)

@app.route("/api/config", methods=["POST"])
def post_config():
    stored = load_config()
    incoming = request.get_json(force=True) or {}
    for key, enabled in env_secret_flags().items():
        if enabled:
            incoming.pop(key, None)  # env wins; never persist posted secrets over it
    merged = Settings.from_dict({**stored, **incoming})
    save_config(merged.to_dict())
    TMDB_LIMITER.configure(merged.requests_per_minute)
    return jsonify({"ok": True})


def _effective_posted(data, key):
    value = str((data or {}).get(key) or "").strip()
    if value:
        return value
    return str(apply_env_secrets(load_config()).get(key) or "")


@app.route("/api/credentials/test/tmdb", methods=["POST"])
def test_tmdb_credentials():
    key = _effective_posted(request.get_json(silent=True), "api_key")
    if not key:
        return jsonify({"ok": False, "message": "No TMDb API key entered."})
    if re.fullmatch(r"eyJ[\w\-]+\.[\w\-]+\.[\w\-]+", key) and len(key) > 80:
        return jsonify({"ok": False,
                        "message": "That looks like a v4 Read Access Token. "
                                   "This app needs the v3 API Key (32 characters) "
                                   "from TMDb API settings."})
    # Single short attempt: the scan retry helper can legitimately take a
    # minute (4 attempts + backoff), which looks hung in a wizard dialog.
    try:
        response = requests.get(
            "https://api.themoviedb.org/3/configuration",
            params={"api_key": key}, timeout=10)
    except requests.Timeout:
        return jsonify({"ok": False,
                        "message": "Timed out after 10 seconds reaching TMDb. "
                                   "Check your internet connection and try again."})
    except requests.ConnectionError as exc:
        return jsonify({"ok": False,
                        "message": f"Could not reach api.themoviedb.org: {exc}"})
    except requests.RequestException as exc:
        return jsonify({"ok": False, "message": f"Connection error: {exc}"})
    status = response.status_code
    if status == 200:
        return jsonify({"ok": True, "message": "TMDb accepted the key."})
    if status in (401, 403):
        return jsonify({"ok": False,
                        "message": "TMDb rejected the key (401). Copy the v3 "
                                   "API Key exactly — no spaces."})
    if status == 429:
        return jsonify({"ok": False,
                        "message": "TMDb rate limit (429). Wait a moment and retry."})
    return jsonify({"ok": False,
                    "message": f"TMDb returned HTTP {status}. Try again shortly."})


@app.route("/api/credentials/test/spotify", methods=["POST"])
def test_spotify_credentials():
    data = request.get_json(silent=True) or {}
    cfg = {
        "spotify_client_id": _effective_posted(data, "spotify_client_id"),
        "spotify_client_secret": _effective_posted(data, "spotify_client_secret"),
    }
    if not cfg["spotify_client_id"] or not cfg["spotify_client_secret"]:
        return jsonify({"ok": False,
                        "message": "Enter both the Client ID and Client Secret."})
    if data.get("spotify_client_id") or data.get("spotify_client_secret"):
        with SPOTIFY_LOCK:
            SPOTIFY_TOKEN["access_token"] = None
            SPOTIFY_TOKEN["expires_at"] = 0
    token = spotify_access_token(cfg)
    if token:
        return jsonify({"ok": True, "message": "Spotify accepted the credentials."})
    return jsonify({"ok": False, "message": "Spotify rejected the credentials."})


@app.route("/api/credentials/test/youtube", methods=["POST"])
def test_youtube_credentials():
    key = _effective_posted(request.get_json(silent=True), "youtube_api_key")
    if HAVE_YTMUSICAPI:
        return jsonify({"ok": True,
                        "message": "ytmusicapi is installed — YouTube Music search is active."})
    if not key:
        return jsonify({"ok": False,
                        "message": "No YouTube API key, and ytmusicapi is not installed. "
                                   "You can skip this step and use search links."})
    payload = http_json(
        "https://www.googleapis.com/youtube/v3/search",
        params={"part": "snippet", "type": "video", "videoCategoryId": "10",
                "q": "test", "maxResults": 1, "key": key})
    if payload and payload.get("items"):
        return jsonify({"ok": True, "message": "YouTube Data API key accepted."})
    return jsonify({"ok": False, "message": "YouTube Data API key was not accepted."})


@app.route("/api/credentials/test/comicvine", methods=["POST"])
def test_comicvine_credentials():
    key = _effective_posted(request.get_json(silent=True), "comicvine_key")
    if not key:
        return jsonify({"ok": False, "message": "No ComicVine API key entered."})
    payload = http_json(
        "https://comicvine.gamespot.com/api/issues/",
        params={"api_key": key, "format": "json", "limit": 1},
        headers={"User-Agent": "StreamCheck/2.1"})
    if payload and "results" in payload:
        return jsonify({"ok": True, "message": "ComicVine accepted the key."})
    return jsonify({"ok": False, "message": "ComicVine did not accept the key."})


CREDENTIAL_KEYS = [
    "api_key", "spotify_client_id", "spotify_client_secret",
    "youtube_api_key", "trakt_client_id", "comicvine_key", "omdb_key",
    "opensubtitles_key", "thetvdb_key", "lastfm_api_key",
]
SERVER_TOKEN_KEYS = ("plex_token", "jellyfin_token")


@app.route("/api/credentials/export")
def export_credentials():
    # Secrets must not be fetchable by a bare navigation/other local page:
    # require the same X-Requested-With header the app's fetch calls send.
    if request.headers.get("X-Requested-With") != "fetch":
        return jsonify({"ok": False, "message": "Use Export keys in Settings."}), 403
    """Download all API keys as JSON so they can be carried between
    installs/versions (snapshots exclude the data folder on purpose)."""
    cfg = apply_env_secrets(load_config())
    keys = {k: cfg.get(k) for k in CREDENTIAL_KEYS if cfg.get(k)}
    server = cfg.get("server") or {}
    tokens = {k: server.get(k) for k in SERVER_TOKEN_KEYS if server.get(k)}
    payload = {
        "app": "StreamCheck", "version": APP_VERSION,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "keys": keys, "server_tokens": tokens,
    }
    return Response(
        json.dumps(payload, indent=2), mimetype="application/json",
        headers={
            "Content-Disposition": "attachment; filename=streamcheck-credentials.json",
            "Cache-Control": "no-store",
        })


@app.route("/api/credentials/import", methods=["POST"])
def import_credentials():
    data = request.get_json(silent=True) or {}
    incoming = data.get("keys")
    if not isinstance(incoming, dict):
        return jsonify({"ok": False,
                        "message": "Expected a JSON object with a 'keys' object."}), 400
    flags = env_secret_flags()
    stored = load_config()
    merged = dict(stored)
    applied, skipped_env = [], []
    for key in CREDENTIAL_KEYS:
        if key not in incoming:
            continue
        value = str(incoming.get(key) or "").strip()
        if not value:
            continue
        if flags.get(key):
            skipped_env.append(key)
            continue
        merged[key] = value
        applied.append(key)
    server = dict(stored.get("server") or {})
    tokens = data.get("server_tokens") or {}
    if isinstance(tokens, dict):
        for token_key in SERVER_TOKEN_KEYS:
            value = str(tokens.get(token_key) or "").strip()
            if value:
                server[token_key] = value
                applied.append(token_key)
    merged["server"] = server
    settings = Settings.from_dict(merged)
    save_config(settings.to_dict())
    TMDB_LIMITER.configure(settings.requests_per_minute)
    return jsonify({"ok": True, "imported": applied, "skipped_env": skipped_env})


@app.route("/api/results/export")
def export_scan_results():
    """Full scan-results backup (all libraries, enriched) as JSON."""
    if request.headers.get("X-Requested-With") != "fetch":
        return jsonify({"ok": False,
                        "message": "Use Export results in the app."}), 403
    cfg = apply_env_secrets(load_config())
    libraries = {}
    for kind in LIBRARY_KINDS:
        libraries[kind] = enrich_rows(list(rows_for_kind(kind)), kind, cfg)
    decisions = {kind: DB.load_decisions(kind) for kind in LIBRARY_KINDS}
    primary = request.args.get("library")
    if primary not in LIBRARY_KINDS:
        primary = max(libraries, key=lambda k: len(libraries[k])) if libraries else "video"
    payload = {"app": "StreamCheck", "version": APP_VERSION,
               "primary_library": primary,
               "exported_at": datetime.now().isoformat(timespec="seconds"),
               "libraries": libraries, "decisions": decisions}
    return Response(
        json.dumps(payload, ensure_ascii=False), mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=streamcheck-results.json",
                 "Cache-Control": "no-store"})


@app.route("/api/results/import", methods=["POST"])
def import_scan_results():
    """Restore scan results previously exported (replaces per-kind rows)."""
    data = request.get_json(silent=True) or {}
    libraries = data.get("libraries")
    if not isinstance(libraries, dict):
        # Accept a single-library payload: {"kind": "music", "rows": [...]}
        if isinstance(data.get("rows"), list) and data.get("kind") in LIBRARY_KINDS:
            libraries = {data["kind"]: data["rows"]}
        else:
            return jsonify({"ok": False,
                            "message": "Expected a scan-results export file."}), 400
    counts = {}
    for kind in LIBRARY_KINDS:
        if kind not in libraries:
            continue
        raw_rows = libraries.get(kind)
        if not isinstance(raw_rows, list):
            continue
        rows = []
        for row in raw_rows[:100000]:
            if isinstance(row, dict) and str(row.get("filepath") or "").strip():
                clean = dict(row)
                clean["filepath"] = str(clean["filepath"])
                rows.append(clean)
        set_rows_for_kind(kind, rows)
        cache = cache_for_kind(kind)
        cache.clear()
        for row in rows:
            cache[row["filepath"]] = {"row": row}
        if kind == "video":
            _save_video_cache()
        else:
            _save_library_cache(kind)
        counts[kind] = len(rows)
    decisions = data.get("decisions")
    if isinstance(decisions, dict):
        for kind in LIBRARY_KINDS:
            entries = decisions.get(kind)
            if isinstance(entries, dict):
                for key, decision in entries.items():
                    if isinstance(decision, dict):
                        DB.put_decision(kind, str(key), decision)
    publish_state()
    primary_kind = data.get("primary_library")
    if primary_kind not in counts or not counts.get(primary_kind):
        primary_kind = max(counts, key=lambda k: counts[k]) if any(counts.values()) else None
    return jsonify({"ok": True, "counts": counts, "primary_kind": primary_kind})


@app.route("/api/install/ytmusicapi", methods=["POST"])
def install_ytmusicapi():
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "ytmusicapi"],
            capture_output=True, text=True, timeout=240)
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500
    tail = ((result.stdout or "") + (result.stderr or ""))[-800:]
    if result.returncode != 0:
        return jsonify({"ok": False, "message": "Install failed.", "output": tail}), 500
    try:
        import importlib
        module = importlib.import_module("ytmusicapi")
        globals()["ytmusicapi"] = module
        globals()["HAVE_YTMUSICAPI"] = True
    except Exception as exc:
        return jsonify({"ok": False, "message": f"Installed but import failed: {exc}",
                        "output": tail}), 500
    return jsonify({"ok": True, "message": "ytmusicapi installed and active.", "output": tail})


def list_drives():
    """All local drives, mapped network drives and discovered network shares."""
    drives = []
    seen = set()

    def add(path, label, kind):
        if path and path not in seen:
            seen.add(path)
            drives.append({"path": path, "label": label, "kind": kind})

    if sys.platform == "win32":
        try:
            import ctypes
            import string
            names = {
                2: "Removable", 3: "Fixed", 4: "Network",
                5: "CD-ROM", 6: "RAM disk",
            }
            get_type = ctypes.windll.kernel32.GetDriveTypeW
            for letter in string.ascii_uppercase:
                entry = f"{letter}:\\"
                try:
                    drive_type = get_type(entry)
                except Exception:
                    continue
                if drive_type not in (0, 1):
                    add(entry, entry.rstrip("\\"), names.get(drive_type, "Drive"))
        except Exception:
            pass
        try:
            output = subprocess.run(
                ["net", "use"], capture_output=True, text=True, timeout=8
            ).stdout
            for line in output.splitlines():
                match = re.search(r"(\\\\\\[^\s]+\\[^\s]+)", line)
                if match:
                    path = match.group(1)
                    add(path, path, "Network")
        except Exception:
            pass
        # Also offer the network root so UNC paths can be typed directly.
        add("\\\\", "Network (UNC)", "Network")
    else:
        add("/", "/", "Root")
        for folder in ("/mnt", "/media", "/Volumes"):
            if os.path.isdir(folder):
                add(folder, folder, "Mounts")
                try:
                    for name in sorted(os.listdir(folder)):
                        path = os.path.join(folder, name)
                        if os.path.isdir(path):
                            add(path, path, "Mount")
                except OSError:
                    pass
    return drives


@app.route("/api/browse")
def browse_dirs():
    path = request.args.get("path") or os.path.expanduser("~")
    if path == "\\\\" or path == "//":
        return jsonify({
            "path": path, "parent": "", "entries": [], "drives": list_drives(),
            "message": "Type a UNC path such as \\\\server\\share and press Go.",
        })
    try:
        entries = [
            {"name": name, "path": os.path.join(path, name)}
            for name in sorted(os.listdir(path))
            if os.path.isdir(os.path.join(path, name))
        ]
        parent = os.path.dirname(path.rstrip(os.sep))
        if os.path.splitdrive(path)[1] in ("", "\\", "/"):
            parent = ""      # drive root: "Up" returns to the drive list
        return jsonify({
            "path": path, "parent": parent, "entries": entries,
            "drives": list_drives(),
        })
    except OSError as exc:
        return jsonify({
            "error": str(exc), "path": path, "entries": [],
            "drives": list_drives(),
        }), 400


@app.route("/api/server/test", methods=["POST"])
def test_server():
    data = request.get_json(force=True)
    kind = data.get("kind", "Plex")
    base = (data.get("url") or "").rstrip("/")
    token = data.get("token", "")
    if not base.startswith(("http://", "https://")):
        return jsonify({"ok": False,
                        "message": "Enter a valid server URL (http://… or https://…)."})
    try:
        if kind == "Plex":
            result = engine._request_with_retry(
                f"{base}/library/sections",
                headers={"X-Plex-Token": token, "Accept": "application/json"},
            )
        else:
            result = engine._request_with_retry(
                f"{base}/System/Info", params={"api_key": token},
            )
        result.raise_for_status()
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)[:200]})


@app.route("/api/scan", methods=["POST"])
def start_scan():
    with STATE_LOCK:
        if STATE["scanning"]:
            return jsonify({"ok": False, "message": "Scan already running"}), 409
    threading.Thread(
        target=scan_worker, args=(apply_env_secrets(request.get_json(force=True) or load_config()),),
        daemon=True,
    ).start()
    return jsonify({"ok": True})


@app.route("/api/stop", methods=["POST"])
def stop_scan():
    engine.cancel_event.set()
    PAUSE_EVENT.set()
    with STATE_LOCK:
        STATE["paused"] = False
        STATE["message"] = "Cancelling..."
    publish_state()
    return jsonify({"ok": True})


@app.route("/api/pause", methods=["POST"])
def pause_scan():
    PAUSE_EVENT.clear()
    with STATE_LOCK:
        STATE["paused"] = True
        STATE["message"] = "Scan paused"
    publish_state()
    return jsonify({"ok": True})


@app.route("/api/resume", methods=["POST"])
def resume_scan():
    PAUSE_EVENT.set()
    with STATE_LOCK:
        STATE["paused"] = False
        STATE["message"] = "Scanning..."
    publish_state()
    return jsonify({"ok": True})


_CLEAR_SNAPSHOT = {"kind": None, "rows": None}
_CONFIRM_SNAPSHOT = {}


@app.route("/api/clear", methods=["POST"])
def clear():
    kind = requested_kind() if request.args.get("library") else "video"
    payload = request.get_json(silent=True) or {}
    if payload.get("library"):
        kind = payload["library"] if payload["library"] in LIBRARY_KINDS else "video"
    _CLEAR_SNAPSHOT.update(kind=kind, rows=list(rows_for_kind(kind) or []))
    if kind == "video":
        engine.all_results = []
    else:
        set_rows_for_kind(kind, [])
    with STATE_LOCK:
        STATE.update(current=0, total=0, filename="", message="Results cleared",
                     errors=[], finished=None, results=0, services=[],
                     library_kind=kind)
    publish_state()
    return jsonify({"ok": True, "library": kind})


@app.route("/api/clear/undo", methods=["POST"])
def undo_clear():
    kind = _CLEAR_SNAPSHOT.get("kind")
    rows = _CLEAR_SNAPSHOT.get("rows")
    if kind is None or rows is None:
        return jsonify({"ok": False, "message": "Nothing to undo."}), 404
    _CLEAR_SNAPSHOT.update(kind=None, rows=None)
    set_rows_for_kind(kind, list(rows))
    with STATE_LOCK:
        STATE.update(results=len(rows), message=f"Restored {len(rows)} row(s)",
                     library_kind=kind)
    publish_state()
    return jsonify({"ok": True, "restored": len(rows), "library": kind})


@app.route("/api/results")
def results():
    rows = filtered_rows()
    if "limit" in request.args:
        try:
            limit = int(request.args.get("limit"))
            offset = int(request.args.get("offset") or 0)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "message": "limit/offset must be integers"}), 400
        if limit < 0:
            page = rows[offset:]
        else:
            page = rows[offset:offset + limit]
        return jsonify({"rows": page, "total": len(rows),
                        "limit": limit, "offset": offset})
    return jsonify(rows)


@app.route("/api/results/confirm", methods=["POST"])
def confirm_rows():
    paths = set((request.get_json(force=True) or {}).get("paths", []))
    count = 0
    stores = [
        ("video", engine.all_results, engine.scan_cache),
        ("music", MUSIC_ROWS, MUSIC_CACHE),
        ("audiobook", AUDIOBOOK_ROWS, AUDIOBOOK_CACHE),
        ("comic", COMIC_ROWS, COMIC_CACHE),
    ]
    for kind_name, store_rows, cache in stores:
        for row in store_rows:
            if row["filepath"] in paths:
                _CONFIRM_SNAPSHOT[row["filepath"]] = (
                    kind_name, bool(row.get("needs_review")),
                    int(row.get("match_confidence") or 0))
                row["needs_review"] = False
                row["match_confidence"] = 100
                entry = cache.get(row["filepath"])
                if isinstance(entry, dict) and isinstance(entry.get("row"), dict):
                    entry["row"]["needs_review"] = False
                    entry["row"]["match_confidence"] = 100
                    _db_put(kind_name, row["filepath"], entry)
                    count += 1
    return jsonify({"ok": True, "confirmed": count})


@app.route("/api/results/unconfirm", methods=["POST"])
def unconfirm_rows():
    requested = (request.get_json(silent=True) or {}).get("paths")
    paths = set(requested) if requested is not None else set(_CONFIRM_SNAPSHOT)
    restored = 0
    for path in list(paths):
        saved = _CONFIRM_SNAPSHOT.pop(path, None)
        if not saved:
            continue
        kind_name, was_review, was_confidence = saved
        for row in rows_for_kind(kind_name):
            if row["filepath"] == path:
                row["needs_review"] = was_review
                row["match_confidence"] = was_confidence
                entry = cache_for_kind(kind_name).get(path)
                if isinstance(entry, dict) and isinstance(entry.get("row"), dict):
                    entry["row"]["needs_review"] = was_review
                    entry["row"]["match_confidence"] = was_confidence
                    _db_put(kind_name, path, entry)
                existing_decision = DB.get_decision(kind_name, decision_key(row)) or {}
                existing_decision.pop("confirmed", None)
                existing_decision.pop("candidate_id", None)
                DB.put_decision(kind_name, decision_key(row), existing_decision)
                restored += 1
                break
    return jsonify({"ok": True, "restored": restored})


@app.route("/api/export")
def export():
    fmt = request.args.get("fmt", "csv")
    kind = requested_kind()
    rows = filtered_rows(kind)
    prefix = f"streamcheck-{kind}"
    if fmt == "json":
        return Response(
            json.dumps(rows, indent=2, ensure_ascii=False),
            mimetype="application/json",
            headers={"Content-Disposition": f"attachment; filename={prefix}.json"},
        )
    if fmt == "m3u":
        lines = ["#EXTM3U"]
        for row in rows:
            duration = int(row.get("duration_sec") or 0)
            if not duration and row.get("runtime"):
                duration = int(row["runtime"]) * 60
            if not duration:
                duration = -1
            creator = row.get("artist") or row.get("author") or row.get("writer") or ""
            label = f"{creator} - {row.get('title') or row.get('matched', '')}" if creator \
                else (row.get("title") or row.get("matched", ""))
            lines.append(f"#EXTINF:{duration},{label}")
            provider_list = (row.get("music_providers") or row.get("audio_providers")
                             or row.get("comic_providers") or row.get("providers_list") or [])
            for provider in provider_list:
                if provider.get("url"):
                    lines.append(f"# {provider.get('name', 'Provider')}: {provider['url']}")
            lines.append(row.get("filepath", ""))
        return Response("\n".join(lines) + "\n", mimetype="audio/x-mpegurl",
                        headers={"Content-Disposition": f"attachment; filename={prefix}.m3u"})
    fields = _export_fields(kind)
    if fmt == "csv":
        return Response(_csv_text(rows, fields), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={prefix}.csv"})
    if fmt == "xlsx" and HAVE_XLSX:
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "StreamCheck"
        sheet.append(fields)
        for row in rows:
            sheet.append([row.get(column, "") for column in fields])
        for index, column in enumerate(fields, start=1):
            sheet.column_dimensions[openpyxl.utils.get_column_letter(index)].width = 20
        buf = io.BytesIO()
        workbook.save(buf)
        buf.seek(0)
        return Response(
            buf.getvalue(),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={prefix}.xlsx"},
        )
    return jsonify({"ok": False, "message": "Unsupported or unavailable format"}), 400

def _export_fields(kind):
    return {
        "video": ["title", "matched", "type", "providers", "resolution", "codec",
                  "year", "rating", "certification", "runtime", "filepath", "change"],
        "music": ["artist", "title", "album", "track_no", "year", "genre", "codec",
                  "duration_sec", "isrc", "providers", "url", "filepath", "change"],
        "audiobook": ["author", "title", "narrator", "series", "series_index", "publisher",
                      "year", "chapters", "duration_sec", "isbn", "asin", "providers",
                      "url", "filepath", "change"],
        "comic": ["series", "number", "volume", "issue_title", "writer", "penciller",
                  "publisher", "year", "page_count", "codec", "isbn", "providers",
                  "url", "filepath", "change"],
    }.get(kind, ["title", "matched", "type", "providers", "resolution", "codec",
                 "year", "rating", "certification", "runtime", "filepath", "change"])


def _csv_text(rows, fields):
    import csv
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def _find_row(kind, path):
    for row in rows_for_kind(kind):
        if row.get("filepath") == path:
            return row
    return None


def _find_row_any(path):
    for kind in LIBRARY_KINDS:
        row = _find_row(kind, path)
        if row is not None:
            return kind, row
    return None, None


def _fmt_gb(num_bytes):
    return f"{(num_bytes or 0) / 1024 ** 3:.2f} GB"


def _offers_from_provider_info(info, title, media_type, cfg):
    subs_only_names = cfg.get("my_subscriptions") or []
    offers = []
    type_map = {"Subscription": "flatrate", "Free": "free",
                "Free with ads": "ads", "Rent": "rent", "Buy": "buy"}
    for segment in str(info.get("description") or "").split(";"):
        if ":" not in segment:
            continue
        label, names_text = segment.split(":", 1)
        offer_type = type_map.get(label.strip())
        if not offer_type:
            continue
        names = [n.strip() for n in names_text.split(",") if n.strip()]
        links = engine._service_links(title, media_type, info.get("region", ""), names)
        for name in names:
            offers.append({
                "provider": name, "type": offer_type,
                "isUserSubscribed": name in subs_only_names,
                "priceFormatted": None,
                "url": links.get(name) or info.get("url", ""),
            })
    return offers


@app.route("/api/decisions", methods=["POST"])
def set_decisions():
    data = request.get_json(silent=True) or {}
    kind = data.get("library") if data.get("library") in LIBRARY_KINDS else "video"
    mode = data.get("decision")  # keep_local | confirmed | None (clear)
    updated = 0
    for path in data.get("paths", []):
        row = _find_row(kind, path)
        if row is None:
            continue
        key = decision_key(row)
        existing = DB.get_decision(kind, key) or {}
        if mode == "keep_local":
            existing["locked"] = True
        elif mode == "confirmed":
            existing["confirmed"] = True
            candidate_id = data.get("candidate_id") or row.get("tmdb_id") or ""
            existing["candidate_id"] = str(candidate_id)
            row["needs_review"] = False
            row["match_confidence"] = 100
            entry = cache_for_kind(kind).get(path)
            if isinstance(entry, dict) and isinstance(entry.get("row"), dict):
                entry["row"]["needs_review"] = False
                entry["row"]["match_confidence"] = 100
                _db_put(kind, path, entry)
        else:
            existing.pop("locked", None)
            existing.pop("confirmed", None)
            existing.pop("candidate_id", None)
        DB.put_decision(kind, key, existing)
        row["user_locked"] = bool(existing.get("locked"))
        updated += 1
    return jsonify({"ok": True, "updated": updated})


@app.route("/api/decisions/reject", methods=["POST"])
def reject_candidate():
    data = request.get_json(silent=True) or {}
    kind = data.get("library") if data.get("library") in LIBRARY_KINDS else "video"
    path = data.get("path", "")
    candidate_id = str(data.get("candidate_id") or "")
    row = _find_row(kind, path)
    if row is None or not candidate_id:
        return jsonify({"ok": False, "message": "Row or candidate not found."}), 404
    key = decision_key(row)
    existing = DB.get_decision(kind, key) or {}
    rejected = [str(x) for x in (existing.get("rejected") or [])]
    if candidate_id not in rejected:
        rejected.append(candidate_id)
    existing["rejected"] = rejected
    existing.pop("confirmed", None)
    DB.put_decision(kind, key, existing)
    if str(row.get("tmdb_id") or "") == candidate_id:
        row["needs_review"] = True
        entry = cache_for_kind(kind).get(path)
        if isinstance(entry, dict) and isinstance(entry.get("row"), dict):
            entry["row"]["needs_review"] = True
            _db_put(kind, path, entry)
    return jsonify({"ok": True, "rejected": rejected})


@app.route("/api/candidates")
def item_candidates():
    kind = requested_kind()
    path = request.args.get("path", "")
    row = _find_row(kind, path)
    if row is None and (request.args.get("q") or "").strip() and kind == "video":
        # Standalone manual search: synthesize a minimal row from the query.
        row = {"filepath": path, "title": (request.args.get("q") or "").strip(),
               "type": "TV" if request.args.get("type") == "tv" else "Film",
               "year": (request.args.get("year") or "").strip(), "tmdb_id": ""}
    if row is None:
        return jsonify({"ok": False, "message": "Row not found."}), 404
    cfg = apply_env_secrets(load_config())
    key = decision_key(row)
    decision = DB.get_decision(kind, key) or {}
    rejected = [str(x) for x in (decision.get("rejected") or [])]
    query = (request.args.get("q") or "").strip()
    cached = DB.get_candidates(kind, path) if not query else None
    if cached is not None:
        visible = [c for c in cached if str(c.get("id")) not in rejected]
        return jsonify({"candidates": visible, "rejected": rejected, "cached": True,
                        "current_id": str(row.get("tmdb_id") or "")})
    candidates = []
    current_id = ""
    if kind == "video":
        media_type = "tv" if row.get("type") == "TV" else "movie"
        if request.args.get("type") in ("tv", "movie"):
            media_type = request.args.get("type")
        region = (cfg.get("region") or "GB").upper()
        # Manual correction searches use the supplied query/year instead of
        # the row's current (possibly wrong) title.
        search_title = query or row.get("title", "")
        search_year = (request.args.get("year") or "").strip() or (
            row.get("year") if media_type == "movie" else None)
        try:
            found = engine.search_candidates(
                cfg.get("api_key", ""), search_title, media_type,
                year=search_year if media_type == "movie" else None,
                limit=8 if query else 5)
        except Exception:
            found = []
        current_id = str(row.get("tmdb_id") or "")
        for index, cand in enumerate(found):
            signals = []
            if normalise_title(cand.get("title", "")) == normalise_title(search_title):
                signals.append("Title exact")
            if cand.get("year") and str(cand.get("year")) == str(search_year or ""):
                signals.append(f"Year match ({cand.get('year')})")
            if str(cand.get("id")) == current_id:
                signals.append("Current match")
                if row.get("runtime"):
                    signals.append(f"Runtime {row['runtime']}m (local)")
            offers = []
            if index < 3 and cand.get("id"):
                try:
                    info = engine._cached_provider(
                        cfg.get("api_key", ""), media_type, cand["id"], region)
                    offers = _offers_from_provider_info(
                        info, cand.get("title", ""), media_type, cfg)
                except Exception:
                    offers = []
            poster = cand.get("poster_path") or ""
            candidates.append({
                "id": str(cand.get("id")), "title": cand.get("title", ""),
                "year": cand.get("year") or None,
                "confidence": int(cand.get("confidence") or 0),
                "matchSignals": signals, "offers": offers,
                "posterUrl": (core.POSTER_BASE_URL + poster) if poster else "",
            })
    else:
        hits = (row.get("music_providers") or row.get("audio_providers")
                or row.get("comic_providers") or row.get("providers_list") or [])
        for hit in hits:
            candidate_id = str(hit.get("external_id") or hit.get("name") or "")
            if not current_id and hit.get("status") == "found":
                current_id = candidate_id
            candidates.append({
                "id": candidate_id,
                "title": hit.get("matched_title") or row.get("title", ""),
                "year": int(row.get("year") or 0) or None,
                "confidence": int(hit.get("confidence") or 0),
                "matchSignals": [f"Matched on {hit.get('name', '')}"]
                + ([f"Runtime {row['runtime']}m (local)"] if row.get("runtime") and hit.get("name") == (row.get("streaming_names") or [""])[0] else []),
                "offers": [{
                    "provider": hit.get("name", ""), "type": "flatrate",
                    "isUserSubscribed": provider_group(hit.get("name")) in {
                        provider_group(s) for s in (cfg.get("my_subscriptions") or [])},
                    "priceFormatted": None, "url": hit.get("url", ""),
                }],
                "posterUrl": hit.get("artwork_url", "") or row.get("artwork_url", ""),
            })
    candidates.sort(key=lambda c: c.get("confidence", 0), reverse=True)
    if not query:
        try:
            DB.put_candidates(kind, path, candidates)
        except Exception:
            pass
    visible = [c for c in candidates if str(c.get("id")) not in rejected]
    return jsonify({"candidates": visible, "rejected": rejected, "cached": False,
                    "current_id": current_id})


@app.route("/api/candidates/confirm", methods=["POST"])
def confirm_candidate():
    data = request.get_json(silent=True) or {}
    kind = data.get("library") if data.get("library") in LIBRARY_KINDS else "video"
    path = data.get("path", "")
    candidate_id = str(data.get("candidate_id") or "")
    row = _find_row(kind, path)
    if row is None or not candidate_id:
        return jsonify({"ok": False, "message": "Row or candidate not found."}), 404
    cfg = apply_env_secrets(load_config())
    if kind == "video":
        media_type = "tv" if row.get("type") == "TV" else "movie"
        region = (cfg.get("region") or "GB").upper()
        try:
            match = engine._fetch_tmdb_by_id(cfg.get("api_key", ""), media_type, candidate_id)
        except (TypeError, ValueError):
            match = None
        if not match:
            return jsonify({"ok": False, "message": "Candidate not found on TMDb."}), 404
        info = engine._cached_provider(cfg.get("api_key", ""), media_type, match["id"], region)
        matched = match["title"] + (f" ({match['year']})" if match.get("year") else "")
        row.update({
            "matched": matched, "providers": info["description"],
            "provider_names": info["names"],
            "streaming_names": info.get("streaming_names", []),
            "rent_buy_names": info.get("rent_buy_names", []),
            "on_streaming": info["streaming"], "url": info.get("url", ""),
            "service_links": engine._service_links(
                match.get("title", ""), media_type, region, info.get("streaming_names", [])),
            "tmdb_id": match.get("id"), "match_confidence": 100,
            "needs_review": False, "change": "", "is_new": False,
        })
        row["providers_list"] = tmdb_watch_hits_from_row(row)
        entry = cache_for_kind("video").get(path)
        if isinstance(entry, dict):
            entry["match"] = match
            entry.setdefault("providers_by_region", {})[region] = info
            entry["row"] = dict(row)
            _db_put("video", path, entry)
        engine._mark_duplicates()
    else:
        row["needs_review"] = False
        row["match_confidence"] = 100
        entry = cache_for_kind(kind).get(path)
        if isinstance(entry, dict) and isinstance(entry.get("row"), dict):
            entry["row"]["needs_review"] = False
            entry["row"]["match_confidence"] = 100
            _db_put(kind, path, entry)
    key = decision_key(row)
    existing = DB.get_decision(kind, key) or {}
    existing["confirmed"] = True
    existing["candidate_id"] = candidate_id
    DB.put_decision(kind, key, existing)
    return jsonify({"ok": True, "matched": row.get("matched", "")})


def _force_reprocess(row, kind, cfg):
    path = row["filepath"]
    if kind == "video":
        engine.scan_cache.pop(path, None)
        engine.search_cache.clear()
        DB.delete_item("video", path)
        return _video_process(path, cfg, 1, 1)
    if kind == "music":
        MUSIC_CACHE.pop(path, None)
        DB.delete_item("music", path)
        return process_music_file(path, cfg)
    if kind == "comic":
        COMIC_CACHE.pop(path, None)
        DB.delete_item("comic", path)
        return process_comic_file(path, cfg)
    # audiobook
    AUDIOBOOK_CACHE.pop(path, None)
    DB.delete_item("audiobook", path)
    files = row.get("book_files") or [path]
    metas = [read_audio_metadata(p) for p in files]
    books = group_audiobooks(metas, cfg.get("folder", ""))
    book = next((b for b in books if b["filepath"] == path), books[0] if books else None)
    if book is None:
        return None
    return process_audiobook_book(
        Item("audiobook", book["filepath"], book["filepath"], book, files=book["files"]), cfg)


@app.route("/api/recheck", methods=["POST"])
def recheck_rows():
    data = request.get_json(silent=True) or {}
    kind = data.get("library") if data.get("library") in LIBRARY_KINDS else "video"
    # Prefer the client's current config (provider toggles/credentials as shown
    # in the UI); fall back to the stored config.
    cfg = apply_env_secrets({**load_config(), **(data.get("cfg") or {})})
    cfg["library_kind"] = kind
    CURRENT_CFG["cfg"] = cfg
    updated = 0
    rows = rows_for_kind(kind)
    for path in data.get("paths", []):
        row = _find_row(kind, path)
        if row is None:
            continue
        try:
            fresh = _force_reprocess(row, kind, cfg)
        except Exception as exc:
            add_error(f"Re-check failed for {os.path.basename(str(path))}: {exc}")
            continue
        if fresh:
            idx = rows.index(row)
            rows[idx] = fresh
            updated += 1
    if kind == "video":
        engine._mark_duplicates()
    else:
        _mark_library_duplicates(rows, kind)
    set_rows_for_kind(kind, rows)
    if kind == "video":
        _save_video_cache()
    else:
        _save_library_cache(kind)
    publish_state()
    return jsonify({"ok": True, "updated": updated})


def _path_size(path):
    try:
        if os.path.isdir(path):
            total = 0
            for root, _dirs, names in os.walk(path):
                for name in names:
                    try:
                        total += os.path.getsize(os.path.join(root, name))
                    except OSError:
                        pass
            return total
        return os.path.getsize(path)
    except OSError:
        return 0


@app.route("/api/delete", methods=["POST"])
def delete_files():
    """Permanently delete scanned files. Dry-run (default) only reports what
    would be deleted; confirmation requires {confirm: true}."""
    data = request.get_json(silent=True) or {}
    paths = data.get("paths", [])
    dry_run = not bool(data.get("confirm"))
    items = []
    for path in paths:
        kind, row = _find_row_any(path)
        if row is None:
            continue
        items.append({"path": path, "kind": kind,
                      "bytes": int(row.get("file_size") or 0)})
    total_bytes = sum(i["bytes"] for i in items)
    if dry_run:
        return jsonify({"ok": True, "dry_run": True, "count": len(items),
                        "bytes": total_bytes,
                        "items": [{"path": i["path"], "bytes": i["bytes"]}
                                  for i in items]})
    deleted, failed, freed = 0, 0, 0
    for item in items:
        path, kind = item["path"], item["kind"]
        _k, row = _find_row_any(path)
        if row is None or not os.path.isfile(path):
            failed += 1
            continue
        try:
            os.remove(path)
        except OSError as exc:
            add_error(f"Delete failed for {os.path.basename(path)}: {exc}")
            failed += 1
            continue
        deleted += 1
        freed += item["bytes"]
        try:
            DB.delete_item(kind, path)
            DB.delete_decision(kind, decision_key(row))
        except Exception:
            pass
        cache_for_kind(kind).pop(path, None)
        rows = rows_for_kind(kind)
        if row in rows:
            rows.remove(row)
    if deleted:
        publish_state()
    return jsonify({"ok": True, "dry_run": False, "count": deleted,
                    "failed": failed, "bytes": freed})


@app.route("/api/quarantine", methods=["POST"])
def quarantine():
    import shutil as _shutil
    data = request.get_json(silent=True) or {}
    paths = data.get("paths", [])
    dry_run = not bool(data.get("confirm"))
    items = []
    for path in paths:
        _kind, row = _find_row_any(path)
        size = int(row.get("file_size") or 0) if row else _path_size(path)
        items.append({"path": path, "bytes": size})
    total_bytes = sum(i["bytes"] for i in items)
    if dry_run:
        return jsonify({"ok": True, "dry_run": True, "count": len(items),
                        "bytes": total_bytes, "items": items})
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    dest_dir = os.path.join(DATA_DIR, "quarantine", stamp)
    os.makedirs(dest_dir, exist_ok=True)
    moves = []
    for item in items:
        src = item["path"]
        if not os.path.exists(src):
            continue
        dest = os.path.join(dest_dir, os.path.basename(src.rstrip(os.sep)) or "item")
        counter = 1
        base_dest = dest
        while os.path.exists(dest):
            counter += 1
            dest = f"{base_dest}.{counter}"
        try:
            _shutil.move(src, dest)
        except OSError as exc:
            add_error(f"Quarantine failed for {os.path.basename(src)}: {exc}")
            continue
        # Remove the row/cache/decision so the library reflects the move;
        # undo restores all of it from the action detail snapshot.
        kind_found, row_found = _find_row_any(src)
        entry = cache_for_kind(kind_found).pop(src, None) if kind_found else None
        decision = None
        if row_found is not None:
            decision = DB.get_decision(kind_found, decision_key(row_found))
            rows_list = rows_for_kind(kind_found)
            if row_found in rows_list:
                rows_list.remove(row_found)
            DB.delete_item(kind_found, src)
            DB.delete_decision(kind_found, decision_key(row_found))
        moves.append({"src": src, "dst": dest, "bytes": item["bytes"],
                      "kind": kind_found, "row": row_found, "entry": entry,
                      "decision": decision})
    action_id = DB.log_action("quarantine", {
        "moves": moves, "bytes": sum(m["bytes"] for m in moves), "undone": False})
    publish_state()
    return jsonify({"ok": True, "dry_run": False, "count": len(moves),
                    "bytes": sum(m["bytes"] for m in moves),
                    "action_id": action_id, "items": moves})


@app.route("/api/quarantine/undo", methods=["POST"])
def quarantine_undo():
    import shutil as _shutil
    data = request.get_json(silent=True) or {}
    action_id = data.get("action_id")
    if not action_id:
        return jsonify({"ok": False, "message": "action_id required."}), 400
    found = DB.get_action(action_id)
    if not found:
        return jsonify({"ok": False, "message": "Action not found."}), 404
    _kind, detail = found
    if detail.get("undone"):
        return jsonify({"ok": False, "message": "Already undone."}), 400
    restored = 0
    for move in detail.get("moves", []):
        src, dst = move.get("dst", ""), move.get("src", "")
        if src and dst and os.path.exists(src):
            if os.path.exists(dst):
                add_error(f"Undo skipped, original path is occupied: {os.path.basename(dst)}")
                continue
            os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
            try:
                _shutil.move(src, dst)
            except OSError as exc:
                add_error(f"Undo failed for {os.path.basename(dst)}: {exc}")
                continue
            restored += 1
            # Restore the library row/cache/decision removed at quarantine.
            kind_found, row_data = move.get("kind"), move.get("row")
            if kind_found in LIBRARY_KINDS and isinstance(row_data, dict):
                rows_list = rows_for_kind(kind_found)
                if not any(r.get("filepath") == dst for r in rows_list):
                    rows_list.append(row_data)
                entry = move.get("entry") or {"row": row_data}
                cache_for_kind(kind_found)[dst] = entry
                DB.put_item(kind_found, dst, entry)
                if isinstance(move.get("decision"), dict):
                    DB.put_decision(kind_found, decision_key(row_data), move["decision"])
                if kind_found == "video":
                    engine._mark_duplicates(rows_list)
                else:
                    _mark_library_duplicates(rows_list, kind_found)
    detail["undone"] = True
    DB.update_action(action_id, detail)
    publish_state()
    return jsonify({"ok": True, "restored": restored})


# ---------------------------------------------------------------------------
# Media analyser (v3): facets, quality score, ffprobe probing, plot data
# ---------------------------------------------------------------------------
def _row_duration_sec(row):
    for key in ("probed_duration_sec", "duration_sec", "runtime"):
        try:
            value = float(row.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return 0.0


def _row_bitrate_bps(row):
    for key in ("video_bitrate", "bitrate"):
        try:
            value = int(row.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value if value > 10000 else value * 1000
    size = int(row.get("file_size") or 0)
    duration = _row_duration_sec(row)
    if size > 0 and duration > 0:
        return int(size * 8 / duration)
    return 0


def media_quality_score(row, kind):
    """Transparent 0-100 quality score from resolution/codec/bitrate/audio."""
    codec = str(row.get("codec") or "").lower()
    if kind == "comic":
        pages = int(row.get("page_count") or 0)
        score = 35
        score += 30 if pages >= 100 else 22 if pages >= 50 else 15 if pages >= 20 else 8 if pages > 0 else 0
        score += 20 if codec else 10
        if row.get("year"):
            score += 5
        return min(100, score)
    bitrate = _row_bitrate_bps(row)
    if kind == "video":
        res = str(row.get("resolution") or row.get("probed_resolution") or "").lower()
        if "2160" in res or "4k" in res:
            res_pts = 35
        elif "1440" in res:
            res_pts = 31
        elif "1080" in res:
            res_pts = 30
        elif "720" in res:
            res_pts = 22
        elif "576" in res or "480" in res:
            res_pts = 13
        elif res:
            res_pts = 16
        else:
            res_pts = 12
        if any(x in codec for x in ("hevc", "x265", "av1")):
            codec_pts = 15
        elif any(x in codec for x in ("h264", "x264", "vc-1", "vc1")):
            codec_pts = 12
        elif any(x in codec for x in ("mpeg4", "divx", "xvid", "wmv")):
            codec_pts = 7
        elif codec:
            codec_pts = 10
        else:
            codec_pts = 10
        if bitrate >= 20_000_000:
            br_pts = 25
        elif bitrate >= 10_000_000:
            br_pts = 21
        elif bitrate >= 5_000_000:
            br_pts = 17
        elif bitrate >= 2_000_000:
            br_pts = 12
        elif bitrate > 0:
            br_pts = 7
        else:
            br_pts = 8
        audio = " ".join(str(x).lower() for x in (row.get("audio_codecs") or []))
        abitrate = int(row.get("audio_bitrate") or 0)
        if any(x in audio for x in ("dts", "truehd", "flac")) or abitrate >= 768_000:
            audio_pts = 25
        elif any(x in audio for x in ("eac3", "ac3", "aac", "opus")) or abitrate >= 128_000:
            audio_pts = 18
        elif audio:
            audio_pts = 12
        else:
            audio_pts = 15
        return min(100, res_pts + codec_pts + br_pts + audio_pts)
    # music / audiobook
    if bitrate >= 900_000:
        br_pts = 55
    elif bitrate >= 320_000:
        br_pts = 45
    elif bitrate >= 256_000:
        br_pts = 38
    elif bitrate >= 192_000:
        br_pts = 30
    elif bitrate >= 128_000:
        br_pts = 20
    elif bitrate > 0:
        br_pts = 10
    else:
        br_pts = 8
    if any(x in codec for x in ("flac", "alac", "wav", "aiff", "dsd")):
        codec_pts = 25
    elif any(x in codec for x in ("opus", "ogg", "aac", "m4a")):
        codec_pts = 15
    elif codec:
        codec_pts = 10
    else:
        codec_pts = 12
    dur_pts = 15 if _row_duration_sec(row) > 0 else 5
    chap_pts = 5 if int(row.get("chapters") or 0) > 0 else 0
    return min(100, br_pts + codec_pts + dur_pts + chap_pts)


def _size_bucket(size):
    size = int(size or 0)
    if size <= 0:
        return "Unknown"
    if size < 10 * 1024 ** 2:
        return "Under 10 MB"
    if size < 100 * 1024 ** 2:
        return "10–100 MB"
    if size < 1024 ** 3:
        return "100 MB–1 GB"
    if size < 4 * 1024 ** 3:
        return "1–4 GB"
    if size < 10 * 1024 ** 3:
        return "4–10 GB"
    return "10 GB+"


def _duration_bucket(seconds):
    seconds = float(seconds or 0)
    if seconds <= 0:
        return "Unknown"
    if seconds < 60:
        return "Under 1 min"
    if seconds < 180:
        return "1–3 min"
    if seconds < 300:
        return "3–5 min"
    if seconds < 600:
        return "5–10 min"
    if seconds < 1800:
        return "10–30 min"
    if seconds < 3600:
        return "30–60 min"
    if seconds < 7200:
        return "1–2 h"
    return "2 h+"


def _bitrate_bucket(bps):
    bps = int(bps or 0)
    if bps <= 0:
        return "Unknown"
    if bps < 128_000:
        return "Under 128 kbps"
    if bps < 256_000:
        return "128–256 kbps"
    if bps < 320_000:
        return "256–320 kbps"
    if bps < 1_000_000:
        return "320 kbps–1 Mbps"
    if bps < 2_500_000:
        return "1–2.5 Mbps"
    if bps < 5_000_000:
        return "2.5–5 Mbps"
    if bps < 10_000_000:
        return "5–10 Mbps"
    if bps < 20_000_000:
        return "10–20 Mbps"
    return "20 Mbps+"


def _quality_grade(score):
    if score >= 85:
        return "A"
    if score >= 70:
        return "B"
    if score >= 55:
        return "C"
    if score >= 40:
        return "D"
    return "F"


def _clean_lang(value):
    text = str(value or "").strip()
    return text.upper() if len(text) <= 3 else text.title()


def row_analysis_values(row, kind):
    """Facet values (possibly several per dimension) for one row."""
    ext = ""
    path = str(row.get("filepath") or "")
    if "." in path:
        ext = path.rsplit(".", 1)[-1].upper()
    codec = _codec_base(row.get("codec"))
    score = media_quality_score(row, kind)
    audio_codecs = [str(x) for x in (row.get("audio_codecs") or []) if str(x).strip()]
    if not audio_codecs and kind in ("music", "audiobook") and codec:
        audio_codecs = [codec]
    video_codec = ""
    if kind == "video":
        video_codec = str(row.get("video_codec") or codec).strip()
    return {
        "container": [row.get("container") or ext or "Unknown"],
        "codec": [codec.upper() if codec else "Unknown"],
        "video_codec": [video_codec.upper() if video_codec else "Unknown"] if kind == "video" else [],
        "audio_codec": [c.upper() for c in dict.fromkeys(audio_codecs)] or ["Unknown"],
        "resolution": [str(row.get("resolution") or row.get("probed_resolution") or "Unknown")],
        "file_size_group": [_size_bucket(row.get("file_size"))],
        "duration_group": [_duration_bucket(_row_duration_sec(row))],
        "bitrate_group": [_bitrate_bucket(_row_bitrate_bps(row))],
        "quality_grade": [_quality_grade(score)],
        "quality_score": ["100" if score >= 100 else f"{score // 10 * 10}–{score // 10 * 10 + 9}"],
        "audio_language": [_clean_lang(x) for x in dict.fromkeys(row.get("audio_languages") or [])] or ["Unknown"],
        "subtitle_language": [_clean_lang(x) for x in dict.fromkeys(row.get("subtitle_languages") or [])] or ["Unknown"],
        "type": [str(row.get("type") or kind.title())],
        "edition": ["Different cut?" if "differs from the streaming cut" in _quality_warning(row)
                    else "Special edition" if _quality_warning(row).startswith("Special")
                    else "Standard"],
        "integrity": [str(row.get("integrity_status") or "Unchecked").title()],
    }


ANALYSIS_DIMENSIONS = [
    "container", "video_codec", "codec", "audio_codec", "resolution",
    "file_size_group", "duration_group", "bitrate_group",
    "quality_grade", "quality_score", "audio_language",
    "subtitle_language", "type", "edition", "integrity",
]


def analysis_facets(rows, kind):
    facets = {dim: {} for dim in ANALYSIS_DIMENSIONS}
    for row in rows:
        values = row_analysis_values(row, kind)
        size = int(row.get("file_size") or 0)
        for dim, vals in values.items():
            if dim not in facets:
                continue
            for val in vals:
                entry = facets[dim].setdefault(val, {"value": val, "count": 0, "bytes": 0})
                entry["count"] += 1
                entry["bytes"] += size
    return {
        dim: sorted(entries.values(), key=lambda e: (-e["count"], e["value"]))
        for dim, entries in facets.items()
    }


@app.route("/api/report")
def availability_report():
    kind = requested_kind()
    cfg = apply_env_secrets(load_config())
    rows = enrich_rows(list(rows_for_kind(kind)), kind, cfg)
    buckets = {
        bucket: {
            "count": sum(1 for r in rows if r.get("decision") == bucket),
            "bytes": sum(int(r.get("file_size") or 0) for r in rows
                         if r.get("decision") == bucket),
        }
        for bucket in DECISION_BUCKETS
    }
    shelves = {}
    for bucket in ("safe_to_delete", "keep_local", "rent_or_buy"):
        shelf_rows = sorted(
            (r for r in rows if r.get("decision") == bucket),
            key=lambda r: int(r.get("file_size") or 0), reverse=True)
        shelves[bucket] = [{
            "title": r.get("matched") or r.get("title", ""),
            "year": r.get("year") or "", "bytes": int(r.get("file_size") or 0),
            "format": r.get("codec") or r.get("resolution") or "",
            "platforms": (r.get("streaming_names") or r.get("provider_names") or []),
            "artwork": r.get("artwork_url")
            or ((core.POSTER_BASE_URL + r["poster_path"]) if r.get("poster_path") else ""),
            "filepath": r.get("filepath", ""),
        } for r in shelf_rows[:12]]
    previous = _previous_snapshot_files(kind)
    changes = (0 if previous is None else
               sum(1 for r in rows if _row_availability_changed(r, kind, previous)))
    upgrade_rows = [r for r in rows if _is_upgrade_candidate(r, kind, cfg)]
    snapshots = DB.load_snapshots(kind)
    history = [{"taken_at": s.get("taken_at", ""), "count": s.get("count", 0),
                "bytes": s.get("bytes", 0)} for s in reversed(snapshots)]
    return jsonify({
        "kind": kind, "region": cfg.get("region") or "GB",
        "total": len(rows), "total_bytes": sum(int(r.get("file_size") or 0) for r in rows),
        "reclaimable_bytes": buckets["safe_to_delete"]["bytes"],
        "needs_review": buckets["needs_review"]["count"],
        "buckets": buckets, "shelves": shelves,
        "duplicates": sum(1 for r in rows if r.get("duplicate")),
        "changes": changes,
        "upgrades": {"count": len(upgrade_rows),
                     "bytes": sum(int(r.get("file_size") or 0) for r in upgrade_rows)},
        "orphans": (len(_orphan_paths(kind, rows)[0])
                    if _orphan_paths(kind, rows)[1] else None),
        "unwatched": (sum(1 for r in rows if _is_unwatched(r))
                      if kind == "video" else 0),
        "stale_unwatched": (sum(1 for r in rows if _is_stale_unwatched(r))
                            if kind == "video" else 0),
        "history": history,
        "last_updated": max([str(r.get("last_seen") or "") for r in rows], default=""),
    })


@app.route("/api/analysis")
def analysis_overview():
    kind = requested_kind()
    rows = list(rows_for_kind(kind))
    return jsonify({"kind": kind, "total": len(rows),
                    "facets": analysis_facets(rows, kind)})


@app.route("/api/analysis/files")
def analysis_files():
    kind = requested_kind()
    dim = request.args.get("dim", "")
    value = request.args.get("value", "")
    if dim not in ANALYSIS_DIMENSIONS:
        return jsonify({"ok": False, "message": "Unknown dimension."}), 400
    rows = list(rows_for_kind(kind))
    matched = []
    for row in rows:
        if value in row_analysis_values(row, kind).get(dim, []):
            matched.append({
                "title": row.get("matched") or row.get("title") or "",
                "filepath": row.get("filepath", ""),
                "file_size": int(row.get("file_size") or 0),
                "codec": row.get("codec") or "",
                "resolution": row.get("resolution") or row.get("probed_resolution") or "",
                "duration_sec": _row_duration_sec(row),
                "bitrate_bps": _row_bitrate_bps(row),
                "quality_score": media_quality_score(row, kind),
                "container": row_analysis_values(row, kind)["container"][0],
            })
    matched.sort(key=lambda r: -r["file_size"])
    return jsonify({"kind": kind, "dim": dim, "value": value,
                    "total": len(matched), "files": matched[:200]})


def _analysis_metric(row, kind, metric):
    if metric == "duration_sec":
        return _row_duration_sec(row)
    if metric == "file_size":
        return float(row.get("file_size") or 0)
    if metric == "bitrate_bps":
        return float(_row_bitrate_bps(row))
    if metric == "quality_score":
        return float(media_quality_score(row, kind))
    if metric == "year":
        try:
            return float(row.get("year") or 0)
        except (TypeError, ValueError):
            return 0.0
    return 0.0


@app.route("/api/analysis/plot")
def analysis_plot():
    kind = requested_kind()
    allowed = ("duration_sec", "file_size", "bitrate_bps", "quality_score", "year")
    x_metric = request.args.get("x", "duration_sec")
    y_metric = request.args.get("y", "file_size")
    if x_metric not in allowed or y_metric not in allowed:
        return jsonify({"ok": False, "message": "Unknown metric."}), 400
    points = []
    for r in rows_for_kind(kind):
        x_val = _analysis_metric(r, kind, x_metric)
        y_val = _analysis_metric(r, kind, y_metric)
        if x_val > 0 and y_val > 0:
            points.append({
                "x": x_val, "y": y_val,
                "title": r.get("matched") or r.get("title") or "",
                "filepath": r.get("filepath", ""),
            })
    total = len(points)
    if total > 5000:  # evenly sample so the payload stays light
        step = total / 5000
        points = [points[int(i * step)] for i in range(5000)]
    return jsonify({"kind": kind, "x": x_metric, "y": y_metric,
                    "total": total, "shown": len(points), "points": points})


def ffprobe_streams(path):
    """Full stream inventory via ffprobe (codecs, languages, bitrates)."""
    if not shutil_which("ffprobe"):
        return {}
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", path],
            capture_output=True, text=True, timeout=20)
        data = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    fmt = data.get("format") or {}
    streams = data.get("streams") or []

    def _int(value):
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]

    def _langs(items):
        out = []
        for item in items:
            tags = item.get("tags") or {}
            lang = tags.get("language") or ""
            if lang and lang.lower() not in ("und", "unknown"):
                out.append(lang)
        return list(dict.fromkeys(out))

    try:
        duration = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if not streams and not fmt.get("format_name"):
        return {}
    fmt_name = str(fmt.get("format_name") or "").split(",")[0].strip()
    container_map = {"matroska": "MKV", "mov": "MOV", "mp3": "MP3",
                     "ogg": "OGG", "flac": "FLAC", "wav": "WAV"}
    container = container_map.get(fmt_name.lower(), fmt_name.upper())
    width, height = _int(video.get("width")), _int(video.get("height"))
    return {
        "probed_duration_sec": duration,
        "container": container,
        "video_codec": str(video.get("codec_name") or ""),
        "probed_resolution": f"{width}x{height}" if width and height else "",
        "video_bitrate": _int(video.get("bit_rate")),
        "audio_bitrate": max((_int(s.get("bit_rate")) for s in audios), default=0),
        "audio_codecs": list(dict.fromkeys(
            str(s.get("codec_name")) for s in audios if s.get("codec_name"))),
        "audio_languages": _langs(audios),
        "subtitle_languages": _langs(subs),
        "bitrate": _int(fmt.get("bit_rate")),
    }


def _apply_probe_info(row, kind, path, info):
    updates = {k: v for k, v in info.items()
               if v not in (None, "", []) and v != 0}
    if not updates:
        return False
    row.update(updates)
    entry = cache_for_kind(kind).get(path)
    if isinstance(entry, dict):
        if isinstance(entry.get("row"), dict):
            entry["row"].update(updates)
        _db_put(kind, path, entry)
    return True


def _verify_file(path, kind):
    """(status, detail, probe_info) for one file: ok/missing/empty/corrupt."""
    if not os.path.exists(path):
        return "missing", "File not found (moved or deleted)", {}
    try:
        size = os.path.getsize(path)
    except OSError:
        return "missing", "File not found (moved or deleted)", {}
    if size == 0:
        return "empty", "Zero-byte file", {}
    if kind == "comic":
        lower = path.lower()
        try:
            if lower.endswith(".pdf"):
                with open(path, "rb") as fh:
                    if fh.read(4) != b"%PDF":
                        return "corrupt", "Not a valid PDF (bad header)", {}
            elif lower.endswith((".cbz", ".epub")):
                import zipfile as _zipfile
                if not _zipfile.is_zipfile(path):
                    return "corrupt", "Not a valid ZIP-based archive", {}
        except OSError as exc:
            return "corrupt", f"Unreadable file: {exc}", {}
        return "ok", "", {}
    info = ffprobe_streams(path)
    if not info:
        return "corrupt", "ffprobe found no readable streams", {}
    if kind in ("music", "audiobook") and not info.get("audio_codecs") \
            and not info.get("probed_duration_sec"):
        return "corrupt", "No audio stream found", info
    if kind == "video" and not info.get("video_codec") and not info.get("audio_codecs"):
        return "corrupt", "No audio or video stream found", info
    return "ok", "", info


# --- Background jobs (probe / verify / wanted-check) -------------------------
JOBS = {}
JOBS_LOCK = threading.Lock()


def _new_job(job_type, kind, total):
    job_id = f"{job_type}-{int(time.time() * 1000)}"
    job = {"id": job_id, "type": job_type, "kind": kind, "status": "running",
           "progress": 0, "total": total, "message": f"{job_type} running",
           "result": {}, "started": datetime.now().isoformat(timespec="seconds"),
           "finished": None, "_cancel": threading.Event()}
    with JOBS_LOCK:
        JOBS[job_id] = job
        # Keep only the most recent 20 jobs in memory.
        for old_id in list(JOBS)[:-20]:
            del JOBS[old_id]
    return job


def _job_public(job):
    return {k: v for k, v in job.items() if not k.startswith("_")}


def _fire_webhooks(event, payload):
    try:
        url = str(apply_env_secrets(load_config()).get("webhook_url") or "").strip()
    except Exception:
        return
    if not url:
        return

    def _send():
        try:
            requests.post(url, json={"event": event, "app": "StreamCheck",
                                     "version": APP_VERSION,
                                     "at": datetime.now().isoformat(timespec="seconds"),
                                     **payload}, timeout=10)
        except Exception as exc:
            add_error(f"Webhook delivery failed: {exc}")

    threading.Thread(target=_send, daemon=True).start()


def _check_wanted_items(kind_filter=None, cfg=None):
    """Check wanted titles against providers; update DB + fire webhooks."""
    cfg = cfg or apply_env_secrets(load_config())
    subs = {provider_group(s) for s in (cfg.get("my_subscriptions") or [])}
    subs_only = bool(cfg.get("subscriptions_only")) and bool(subs)
    available = 0
    for item in DB.list_wanted(kind_filter):
        if item["kind"] == "video":
            providers = []
            for media_type in ("movie", "tv"):
                try:
                    found = engine.search_candidates(
                        cfg.get("api_key", ""), item["title"], media_type,
                        year=item.get("year") or None, limit=5)
                except Exception:
                    found = []
                best = None
                for cand in found:
                    score = match_score(item["title"], cand, item.get("year"))
                    if best is None or score > best[0]:
                        best = (score, cand)
                if best and best[0] >= 70:
                    try:
                        info = engine._cached_provider(
                            cfg.get("api_key", ""), media_type, best[1]["id"],
                            (cfg.get("region") or "GB").upper())
                        providers = sorted({provider_group(n) for n in
                                            info.get("streaming_names", [])})
                    except Exception:
                        providers = []
                    break
        elif item["kind"] == "music":
            local = {"title": item["title"], "artist": item.get("artist", ""),
                     "album": "", "duration_sec": 0, "filepath": "",
                     "bitrate": 0, "codec": ""}
            CURRENT_CFG["cfg"] = cfg
            try:
                match = match_music_track(local, cfg)
            except Exception:
                match = None
            hits = (match or {}).get("providers") or []
            providers = sorted({provider_group(h.get("name")) for h in hits
                                if isinstance(h, dict) and h.get("status") == "found"
                                and h.get("name")})
        else:
            providers = []
        usable = [p for p in providers if not subs_only or p in subs]
        status = "available" if usable else "pending"
        was_available = item.get("status") == "available"
        DB.update_wanted_check(item["id"], providers, status)
        if status == "available":
            available += 1
            if not was_available:
                _fire_webhooks("wanted_available", {
                    "title": item["title"], "kind": item["kind"],
                    "providers": usable})
    return available


def _run_job(job):
    cancel = job["_cancel"]
    kind = job["kind"]
    try:
        if job["type"] == "probe":
            rows = {r.get("filepath"): r for r in rows_for_kind(kind) if r.get("filepath")}
            targets = job.get("_paths") or list(rows)
            probed = failed = 0
            for path in targets:
                if cancel.is_set():
                    job["status"] = "cancelled"
                    break
                info = ffprobe_streams(path)
                if info and _apply_probe_info(rows.get(path, {}), kind, path, info):
                    probed += 1
                else:
                    failed += 1
                job["progress"] += 1
            job["result"] = {"probed": probed, "failed": failed}
            job["message"] = f"Probed {probed} file(s), {failed} failed"
        elif job["type"] == "verify":
            rows = {r.get("filepath"): r for r in rows_for_kind(kind) if r.get("filepath")}
            targets = job.get("_paths") or list(rows)
            counts = {"ok": 0, "corrupt": 0, "missing": 0, "empty": 0}
            for path in targets:
                if cancel.is_set():
                    job["status"] = "cancelled"
                    break
                status, detail, info = _verify_file(path, kind)
                counts[status] = counts.get(status, 0) + 1
                row = rows.get(path)
                if row is not None:
                    updates = {"integrity_status": status,
                               "integrity_detail": detail,
                               "integrity_checked_at": datetime.now().isoformat(timespec="seconds")}
                    if info:
                        updates.update({k: v for k, v in info.items()
                                        if v not in (None, "", []) and v != 0})
                    _apply_probe_info(row, kind, path, updates)
                job["progress"] += 1
            job["result"] = counts
            job["message"] = (f"Verified {sum(counts.values())} file(s): "
                              f"{counts.get('ok', 0)} ok, {counts.get('corrupt', 0)} corrupt, "
                              f"{counts.get('missing', 0)} missing, {counts.get('empty', 0)} empty")
        elif job["type"] == "identical":
            _run_identical_job(job, kind)
        elif job["type"] == "leftovers":
            _run_leftovers_job(job)
        elif job["type"] == "franchises":
            _run_franchise_job(job)
        elif job["type"] == "lastfm":
            _run_lastfm_job(job)
        elif job["type"] == "server-history":
            _run_server_history_job(job)
        elif job["type"] == "wanted-check":
            items = DB.list_wanted(kind if kind in LIBRARY_KINDS else None)
            job["total"] = len(items)
            available = _check_wanted_items(
                kind if kind in LIBRARY_KINDS else None)
            job["progress"] = len(items)
            job["result"] = {"available": available, "checked": len(items)}
            job["message"] = f"{available} wanted title(s) now available"
        if job["status"] != "cancelled":
            job["status"] = "done"
    except Exception as exc:
        job["status"] = "error"
        job["message"] = f"Job failed: {exc}"
        add_error(f"Background job {job['type']} failed: {exc}")
    job["finished"] = datetime.now().isoformat(timespec="seconds")
    publish_state()


@app.route("/api/jobs", methods=["GET", "POST"])
def jobs_endpoint():
    if request.method == "GET":
        with JOBS_LOCK:
            jobs = sorted(JOBS.values(), key=lambda j: j["started"], reverse=True)[:20]
        return jsonify({"jobs": [_job_public(j) for j in jobs]})
    data = request.get_json(silent=True) or {}
    job_type = data.get("type") or ""
    kind = data.get("library") if data.get("library") in LIBRARY_KINDS else requested_kind()
    if job_type == "wanted-check" and data.get("library") == "all":
        kind = "all"
    if job_type not in ("probe", "verify", "wanted-check", "identical", "leftovers",
                        "franchises", "lastfm", "server-history"):
        return jsonify({"ok": False, "message": "Unknown job type."}), 400
    if job_type in ("probe", "verify") and not shutil_which("ffprobe") \
            and not (job_type == "verify" and kind == "comic"):
        return jsonify({"ok": False,
                        "message": "ffprobe was not found. Install ffmpeg first."}), 400
    paths = data.get("paths")
    if job_type == "wanted-check":
        total = len(DB.list_wanted(kind))
    else:
        known = {r.get("filepath") for r in rows_for_kind(kind)}
        total = len([p for p in paths if p in known]) if isinstance(paths, list) and paths else len(known)
    job = _new_job(job_type, kind, total)
    job["_paths"] = [p for p in paths if p in known] \
        if isinstance(paths, list) and paths else None
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return jsonify({"ok": True, "job": _job_public(job)})


@app.route("/api/jobs/<job_id>", methods=["GET", "POST"])
def job_endpoint(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        return jsonify({"ok": False, "message": "Job not found."}), 404
    if request.method == "POST":
        job["_cancel"].set()
        job["status"] = "cancelled"
        return jsonify({"ok": True, "job": _job_public(job)})
    return jsonify({"job": _job_public(job)})


@app.route("/api/wanted", methods=["GET", "POST"])
def wanted_endpoint():
    if request.method == "GET":
        kind = request.args.get("library")
        return jsonify({"items": DB.list_wanted(
            kind if kind in LIBRARY_KINDS else None)})
    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "").strip()
    kind = data.get("kind") if data.get("kind") in LIBRARY_KINDS else requested_kind()
    if not title:
        return jsonify({"ok": False, "message": "Title is required."}), 400
    wanted_id = DB.add_wanted(kind, title, data.get("year") or "",
                              data.get("artist") or "")
    return jsonify({"ok": True, "id": wanted_id})


@app.route("/api/wanted/<int:wanted_id>", methods=["DELETE"])
def wanted_delete(wanted_id):
    DB.delete_wanted(wanted_id)
    return jsonify({"ok": True})


@app.route("/api/analysis/probe", methods=["POST"])
def analysis_probe():
    data = request.get_json(silent=True) or {}
    kind = data.get("library") if data.get("library") in LIBRARY_KINDS else requested_kind()
    if not shutil_which("ffprobe"):
        return jsonify({"ok": False,
                        "message": "ffprobe was not found. Install ffmpeg to probe files."}), 400
    rows = {r.get("filepath"): r for r in rows_for_kind(kind) if r.get("filepath")}
    wanted = data.get("paths")
    if isinstance(wanted, list) and wanted:
        all_targets = [p for p in wanted if p in rows]
        offset = 0
    else:
        all_targets = list(rows)
        try:
            offset = max(0, int(data.get("offset") or 0))
        except (TypeError, ValueError):
            offset = 0
    try:
        limit = max(1, min(2000, int(data.get("limit") or 500)))
    except (TypeError, ValueError):
        limit = 500
    targets = all_targets[offset:offset + limit]
    next_offset = offset + len(targets)
    probed = {"n": 0, "failed": 0}

    def _probe(path):
        info = ffprobe_streams(path)
        if not info:
            probed["failed"] += 1
            return
        row = rows[path]
        updates = {k: v for k, v in info.items()
                   if v not in (None, "", []) and v != 0}
        row.update(updates)
        entry = cache_for_kind(kind).get(path)
        if isinstance(entry, dict):
            if isinstance(entry.get("row"), dict):
                entry["row"].update(updates)
            _db_put(kind, path, entry)
        probed["n"] += 1

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_probe, targets))
    return jsonify({"ok": True, "probed": probed["n"], "failed": probed["failed"],
                    "total": len(all_targets), "offset": offset,
                    "next_offset": next_offset,
                    "done": next_offset >= len(all_targets)})


def _make_pdf_bytes(title, lines):
    def esc_text(s):
        text = str(s).encode("latin-1", "replace").decode("latin-1")
        return (text.replace(chr(92), chr(92) * 2)
                .replace("(", chr(92) + "(")
                .replace(")", chr(92) + ")"))

    per_page = 45
    pages = [lines[i:i + per_page] for i in range(0, max(1, len(lines)), per_page)] or [[]]

    def content_stream(page_lines, first=False):
        out = ["BT /F1 16 Tf 50 800 Td (" + esc_text(title) + ") Tj ET"]
        y = 770 if first else 800
        out.append(f"BT /F1 10 Tf 50 {y} Td 14 TL")
        for line in page_lines:
            out.append("(" + esc_text(line) + ") Tj T*")
        out.append("ET")
        return "\n".join(out).encode("latin-1")

    font_obj = 3
    page_obj_start = 4
    bodies = []
    kids = []
    for i, _page_lines in enumerate(pages):
        kids.append(f"{page_obj_start + i * 2} 0 R")
    bodies.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    bodies.append(
        f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(pages)} >>".encode("latin-1"))
    bodies.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, page_lines in enumerate(pages):
        page_id = page_obj_start + i * 2
        content_id = page_id + 1
        bodies.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 {font_obj} 0 R >> >> /Contents {content_id} 0 R >>".encode("latin-1"))
        stream = content_stream(page_lines, first=(i == 0))
        bodies.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for idx, body in enumerate(bodies, start=1):
        offsets.append(len(out))
        out += f"{idx} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(bodies) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(bodies) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n").encode("latin-1")
    return bytes(out)

@app.route("/api/report/pdf")
def report_pdf():
    kind = requested_kind()
    cfg = apply_env_secrets(load_config())
    rows = enrich_rows(list(rows_for_kind(kind)), kind, cfg)
    region = cfg.get("region") or "GB"
    lines = [
        f"StreamCheck Availability Report ({region})",
        f"{len(rows)} titles scanned - "
        f"{_fmt_gb(sum(int(r.get('file_size') or 0) for r in rows if r.get('decision') == 'safe_to_delete'))} safe to free up",
        "",
    ]
    for bucket in ("safe_to_delete", "rent_or_buy", "keep_local", "needs_review", "error"):
        bucket_rows = [r for r in rows if r.get("decision") == bucket]
        lines.append(f"{bucket.upper()} ({len(bucket_rows)})")
        for row in bucket_rows:
            platforms = ", ".join(row.get("streaming_names") or row.get("provider_names") or [])
            lines.append(
                f"- {row.get('matched') or row.get('title', '')} ({row.get('year') or '?'})"
                f" - {_fmt_gb(int(row.get('file_size') or 0))} - {platforms}")
        lines.append("")
    pdf = _make_pdf_bytes("StreamCheck Availability Report", lines)
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename=streamcheck-report-{kind}.pdf"})


@app.route("/api/export/selected", methods=["POST"])
def export_selected():
    data = request.get_json(silent=True) or {}
    kind = data.get("library") if data.get("library") in LIBRARY_KINDS else "video"
    by_path = {r.get("filepath"): r for r in rows_for_kind(kind)}
    rows = [by_path[p] for p in data.get("paths", []) if p in by_path]
    fmt = data.get("fmt") or "csv"
    if fmt == "json":
        return Response(json.dumps(rows, indent=2, ensure_ascii=False),
                        mimetype="application/json",
                        headers={"Content-Disposition": f"attachment; filename=streamcheck-{kind}-selected.json"})
    return Response(_csv_text(rows, _export_fields(kind)), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=streamcheck-{kind}-selected.csv"})



@app.route("/api/media")
def serve_media():
    """Stream a scanned local file into the inspector's media player.

    Only files present in scan results are served (no arbitrary paths);
    conditional=True gives Range support so audio/video can seek.
    """
    path = request.args.get("path", "")
    _kind, row = _find_row_any(path)
    if row is None or not os.path.isfile(path):
        return jsonify({"ok": False, "message": "Media file not found."}), 404
    response = send_file(os.path.abspath(path), conditional=True)
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Cache-Control"] = "private, max-age=300"
    return response


@app.route("/api/open", methods=["POST"])
def open_item():
    data = request.get_json(force=True)
    target, kind = data.get("target", ""), data.get("kind", "url")
    try:
        if kind == "folder" and os.path.exists(target):
            # Open the containing folder itself. (Explorer's /select form
            # proved unreliable with spaces/network paths, silently opening
            # the default folder instead.)
            abspath = os.path.abspath(target)
            folder = abspath if os.path.isdir(abspath) else os.path.dirname(abspath)
            os.startfile(folder)
        elif kind == "file" and os.path.exists(target):
            os.startfile(target)
        elif kind == "url" and target:
            webbrowser.open(target)
        else:
            return jsonify({"ok": False, "message": "Target not found"}), 400
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@app.route("/api/shows")
def shows():
    return jsonify(grouped_data(requested_kind(), apply_env_secrets(load_config())))


@app.route("/api/health")
def health():
    return jsonify(health_data(requested_kind()))


# ---------------------------------------------------------------------------
# v4.1: server play data, watch/listen history, cleanup actions, gaps, disk use
# ---------------------------------------------------------------------------
MB_HEADERS = {"User-Agent": "StreamCheck/4.1 (local media checker)"}
COVER_FILE_NAMES = ("folder.jpg", "folder.png", "cover.jpg", "cover.png",
                    "front.jpg", "front.png")
TV_TYPES = ("tv", "tv show", "show", "series", "episode")
_TIDY_CACHE = {"at": 0.0, "library": "", "data": None}
_MB_LAST_CALL = {"at": 0.0}


def _epoch_iso(value):
    try:
        return datetime.fromtimestamp(int(value)).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return ""


def _is_tv_row(row):
    return (str(row.get("type") or "").lower() in TV_TYPES
            or (row.get("season") is not None and bool(row.get("episodes"))))


def _under_roots(path, roots):
    target = os.path.normcase(os.path.abspath(path))
    for root in roots:
        base = os.path.normcase(os.path.abspath(root)).rstrip("\\/")
        if target.startswith(base + os.sep):
            return True
    return False


def _root_for(path, roots):
    target = os.path.normcase(os.path.abspath(path))
    best, best_len = "", -1
    for root in roots:
        base = os.path.normcase(os.path.abspath(root)).rstrip("\\/")
        if target.startswith(base + os.sep) and len(base) > best_len:
            best, best_len = os.path.abspath(root), len(base)
    return best


def _int_arg(name, default, lo, hi):
    try:
        return max(lo, min(hi, int(request.args.get(name, default))))
    except (TypeError, ValueError):
        return default


def fetch_server_play(cfg):
    """Play counts and last-played times per file, from Plex or Jellyfin."""
    engine.server_config = cfg.get("server", {}) or {}
    source = cfg.get("source", "Folder")
    plays = {}

    def add(path, count, last):
        if not path:
            return
        entry = plays.setdefault(path, {"count": 0, "last": ""})
        try:
            entry["count"] = max(entry["count"], int(count or 0))
        except (TypeError, ValueError):
            pass
        entry["last"] = max(entry["last"], last or "")

    if source == "Plex":
        base = engine.server_config.get("plex_url", "").rstrip("/")
        token = engine.server_config.get("plex_token", "").strip()
        if not base or not token:
            raise ValueError("Set the Plex URL and token in Server settings.")
        headers = {"X-Plex-Token": token, "Accept": "application/json"}
        sections = engine._request_with_retry(f"{base}/library/sections", headers=headers)
        sections.raise_for_status()
        codes = {"movie": 1, "show": 4, "artist": 10}
        for section in sections.json().get("MediaContainer", {}).get("Directory", []):
            code = codes.get(section.get("type"))
            if not code or not section.get("key"):
                continue
            listing = engine._request_with_retry(
                f"{base}/library/sections/{section['key']}/all?type={code}", headers=headers)
            listing.raise_for_status()
            for item in listing.json().get("MediaContainer", {}).get("Metadata", []):
                last = _epoch_iso(item.get("lastViewedAt"))
                for media in item.get("Media", []):
                    for part in media.get("Part", []):
                        add(part.get("file"), item.get("viewCount"), last)
    elif source == "Jellyfin":
        base = engine.server_config.get("jellyfin_url", "").rstrip("/")
        token = engine.server_config.get("jellyfin_token", "").strip()
        if not base or not token:
            raise ValueError("Set the Jellyfin URL and API key in Server settings.")
        response = engine._request_with_retry(
            f"{base}/Items",
            params={"api_key": token, "Recursive": "true",
                    "IncludeItemTypes": "Movie,Episode,Audio,AudioBook",
                    "Fields": "Path,UserData"})
        response.raise_for_status()
        for item in response.json().get("Items", []):
            data = item.get("UserData") or {}
            add(item.get("Path"), data.get("PlayCount"),
                str(data.get("LastPlayedDate") or "")[:19])
    return plays


def _merged_history():
    merged = {}
    for payload in DB.load_histories().values():
        for key, entry in (payload.get("agg") or {}).items():
            current = merged.setdefault(key, {"count": 0, "last": ""})
            current["count"] = max(current["count"], int(entry.get("count") or 0))
            current["last"] = max(current["last"], str(entry.get("last") or ""))
    return merged


def _apply_history_to_rows(kind, rows):
    """Merge server play counts and imported history into library rows.
    Only ever raises play counts and watched flags (max semantics)."""
    if not rows or kind not in ("video", "music"):
        return 0
    tools.apply_history(rows, kind, _merged_history())
    plays = DB.load_items("play")
    for row in rows:
        entry = plays.get(row.get("filepath") or "")
        if not entry:
            continue
        count = int(entry.get("count") or 0)
        row["play_count"] = max(int(row.get("play_count") or 0), count)
        row["last_watched"] = max(str(row.get("last_watched") or ""),
                                  str(entry.get("last") or ""))
        if count > 0:
            row["watched"] = True
    return sum(1 for row in rows if int(row.get("play_count") or 0) > 0)


def _lastfm_entries(cfg, max_pages=300):
    user = str(cfg.get("lastfm_user") or "").strip()
    key = str(cfg.get("lastfm_api_key") or "").strip()
    if not user or not key:
        raise ValueError("Set the Last.fm username and API key in Settings.")
    entries, page, total_pages = [], 1, 1
    while page <= min(total_pages, max_pages):
        response = engine._request_with_retry(
            "https://ws.audioscrobbler.com/2.0/",
            params={"method": "user.getrecenttracks", "user": user, "api_key": key,
                    "format": "json", "limit": 200, "page": page})
        response.raise_for_status()
        payload = response.json()
        if "error" in payload:
            raise ValueError(payload.get("message") or "Last.fm returned an error.")
        attrs = payload.get("recenttracks", {}).get("@attr", {})
        total_pages = int(attrs.get("totalPages") or 1)
        entries.extend(tools.parse_lastfm_recent(payload))
        page += 1
    return entries, page - 1


def _store_history(source, entries):
    agg = tools.aggregate_history(entries)
    last = max((e.get("watched_at") or "" for e in entries), default="")
    DB.put_history(source, {"entries": len(entries), "last": last,
                            "updated": datetime.now().isoformat(timespec="seconds"),
                            "agg": agg})
    return agg


def _recompute_duplicates(kind):
    rows = rows_for_kind(kind)
    if kind == "video":
        engine._mark_duplicates(rows)
    else:
        _mark_library_duplicates(rows, kind)


def _detach_library_entry(path):
    kind, row = _find_row_any(path)
    if row is None:
        return None
    entry = cache_for_kind(kind).pop(path, None)
    decision = DB.get_decision(kind, decision_key(row))
    rows_list = rows_for_kind(kind)
    if row in rows_list:
        rows_list.remove(row)
    DB.delete_item(kind, path)
    DB.delete_decision(kind, decision_key(row))
    return {"kind": kind, "row": dict(row), "entry": entry, "decision": decision}


def _attach_library_entry(info, path, recompute=True):
    kind, row = info.get("kind"), dict(info.get("row") or {})
    if kind not in LIBRARY_KINDS or not row:
        return
    row["filepath"] = path
    rows_list = rows_for_kind(kind)
    if not any(r.get("filepath") == path for r in rows_list):
        rows_list.append(row)
    entry = dict(info.get("entry") or {"row": row})
    entry["row"] = row
    cache_for_kind(kind)[path] = entry
    DB.put_item(kind, path, entry)
    if isinstance(info.get("decision"), dict):
        DB.put_decision(kind, decision_key(row), info["decision"])
    if recompute:
        _recompute_duplicates(kind)


def _is_reviewed(decision):
    return bool(decision) and bool(decision.get("locked") or decision.get("confirmed")
                                    or decision.get("rejected"))


def _mb_get(url, params):
    wait = 1.1 - (time.time() - _MB_LAST_CALL["at"])
    if wait > 0:
        time.sleep(wait)
    _MB_LAST_CALL["at"] = time.time()
    response = engine._request_with_retry(url, params=params, headers=MB_HEADERS)
    response.raise_for_status()
    return response.json()


def _musicbrainz_discography(artist):
    key = tools.norm_title(artist)
    cached = DB.lookup_get("mb_discography", key, ttl=7 * 86400)
    if cached is not None:
        return cached
    found = _mb_get("https://musicbrainz.org/ws/2/artist/",
                    {"query": f'artist:"{artist}"', "fmt": "json", "limit": 5})
    artists = found.get("artists") or []
    exact = [a for a in artists if tools.norm_title(a.get("name", "")) == key]
    chosen = (exact or artists[:1] or [None])[0]
    if not chosen or not chosen.get("id"):
        return {"artist": artist, "mbid": "", "titles": [],
                "error": "Artist not found on MusicBrainz."}
    titles, offset = [], 0
    while offset < 1000:
        page = _mb_get("https://musicbrainz.org/ws/2/release-group",
                       {"artist": chosen["id"], "type": "album", "fmt": "json",
                        "limit": 100, "offset": offset})
        groups = page.get("release-groups") or []
        titles.extend(g["title"] for g in groups
                      if g.get("title") and not g.get("secondary-types"))
        offset += len(groups)
        if not groups or offset >= int(page.get("release-group-count") or 0):
            break
    result = {"artist": chosen.get("name") or artist, "mbid": chosen["id"],
              "titles": titles, "error": ""}
    DB.lookup_put("mb_discography", key, result)
    return result


def _tmdb_collection(api_key, collection_id):
    key = str(collection_id)
    cached = DB.lookup_get("tmdb_collection", key, ttl=7 * 86400)
    if cached is not None:
        return cached
    response = engine._request_with_retry(
        f"https://api.themoviedb.org/3/collection/{collection_id}",
        params={"api_key": api_key})
    response.raise_for_status()
    data = response.json()
    parts = [{"tmdb_id": p.get("id"), "title": p.get("title") or p.get("original_title") or "",
              "release_date": p.get("release_date") or ""}
             for p in data.get("parts", []) if p.get("id")]
    result = {"name": data.get("name") or "", "parts": parts}
    DB.lookup_put("tmdb_collection", key, result)
    return result


def _run_identical_job(job, kind):
    entries = []
    for row in rows_for_kind(kind):
        path = row.get("filepath")
        if not path:
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        entries.append({"path": path, "size": st.st_size, "mtime": st.st_mtime})
    job["total"] = len(entries)
    cache = DB.load_items("hash")
    groups = tools.identical_groups(entries, cache)
    DB.sync_items("hash", cache)
    job["result"] = {"groups": groups}
    job["message"] = f"{len(groups)} identical group(s) found"


def _run_leftovers_job(job):
    roots = _library_roots(apply_env_secrets(load_config()))
    items = tools.scan_leftovers(roots, min_age_hours=24)
    job["result"] = {"items": items}
    job["message"] = f"{len(items)} leftover item(s) found"


def _run_franchise_job(job):
    cfg = apply_env_secrets(load_config())
    api_key = str(cfg.get("api_key") or "").strip()
    if not api_key:
        raise ValueError("Set a TMDb API key first.")
    region = (cfg.get("region") or "GB").upper()
    films = [r for r in rows_for_kind("video") if r.get("tmdb_id") and not _is_tv_row(r)]
    job["total"] = len(films)
    for index, row in enumerate(films, start=1):
        if job["_cancel"].is_set():
            job["status"] = "cancelled"
            return
        if row.get("collection_id") is None:
            try:
                details = engine.get_title_details(api_key, "movie", int(row["tmdb_id"]), region)
            except (requests.RequestException, ValueError, TypeError):
                details = {}
            if details.get("collection_id"):
                row["collection_id"] = details["collection_id"]
                row["collection"] = details.get("collection", "")
        job["progress"] = index
    collections = {}
    for cid in sorted({int(r["collection_id"]) for r in films if r.get("collection_id")}):
        try:
            collections[cid] = _tmdb_collection(api_key, cid)
        except (requests.RequestException, ValueError) as exc:
            add_error(f"Collection {cid} lookup failed: {exc}")
    gaps = tools.franchise_gaps(films, collections)
    job["result"] = {"collections": gaps}
    job["message"] = f"{len(gaps)} franchise(s) with missing films"


def _run_lastfm_job(job):
    cfg = apply_env_secrets(load_config())
    entries, pages = _lastfm_entries(cfg)
    agg = _store_history("lastfm", entries)
    rows = rows_for_kind("music")
    matched = tools.apply_history(rows, "music", agg)
    _apply_history_to_rows("music", rows)
    job["result"] = {"tracks": len(entries), "matched": matched, "pages": pages}
    job["message"] = f"Imported {len(entries)} play(s); matched {matched} track(s)"


def _run_server_history_job(job):
    cfg = apply_env_secrets(load_config())
    plays = fetch_server_play(cfg)
    DB.sync_items("play", plays)
    matched = 0
    for kind in ("video", "music"):
        matched += _apply_history_to_rows(kind, rows_for_kind(kind))
    job["result"] = {"files": len(plays), "matched": matched}
    job["message"] = f"Read play data for {len(plays)} file(s)"


@app.route("/api/history/sync-server", methods=["POST"])
def history_sync_server():
    job = _new_job("server-history", requested_kind(), 0)
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return jsonify({"ok": True, "job": _job_public(job)})


@app.route("/api/history/import", methods=["POST"])
def history_import():
    data = request.get_json(silent=True) or {}
    source = str(data.get("source") or "")
    content = str(data.get("content") or "")
    try:
        if source == "letterboxd":
            entries = tools.parse_letterboxd_csv(content)
        elif source == "trakt":
            entries = tools.parse_trakt_history(json.loads(content or "[]"))
        else:
            return jsonify({"ok": False, "message": "Choose Letterboxd or Trakt."}), 400
    except (ValueError, TypeError) as exc:
        return jsonify({"ok": False, "message": f"Could not read that file: {exc}"}), 400
    if not entries:
        return jsonify({"ok": False, "message": "No watch entries found in that file."}), 400
    agg = _store_history(source, entries)
    rows = rows_for_kind("video")
    matched = tools.apply_history(rows, "video", agg)
    _apply_history_to_rows("video", rows)
    publish_state()
    return jsonify({"ok": True, "entries": len(entries), "matched": matched,
                    "message": f"Imported {len(entries)} entries, matched {matched} titles."})


@app.route("/api/history/summary")
def history_summary():
    sources = [{"source": name, "entries": int(payload.get("entries") or 0),
                "last": payload.get("last") or ""}
               for name, payload in sorted(DB.load_histories().items())]
    return jsonify({"sources": sources, "titles": len(_merged_history())})


@app.route("/api/progress")
def progress_route():
    kind = requested_kind()
    rows = rows_for_kind(kind)
    decisions = DB.load_decisions(kind)
    reviewed = sum(1 for row in rows if _is_reviewed(decisions.get(decision_key(row))))
    return jsonify({"reviewed": reviewed, "total": len(rows)})


@app.route("/api/gaps/comics")
def gaps_comics():
    return jsonify({"series": tools.comic_issue_gaps(rows_for_kind("comic"))})


@app.route("/api/gaps/discography")
def gaps_discography():
    artist = (request.args.get("artist") or "").strip()
    if not artist:
        return jsonify({"error": "Enter an artist name."})
    key = tools.norm_title(artist)
    owned = sorted({row.get("album") for row in rows_for_kind("music")
                    if row.get("album") and tools.norm_title(
                        row.get("artist") or row.get("album_artist") or "") == key})
    try:
        found = _musicbrainz_discography(artist)
    except (requests.RequestException, ValueError) as exc:
        return jsonify({"error": f"MusicBrainz lookup failed: {exc}"})
    if found.get("error"):
        return jsonify({"error": found["error"]})
    gaps = tools.discography_gaps(owned, found["titles"])
    return jsonify({"artist": found["artist"], "mbid": found["mbid"],
                    "owned": gaps["owned"], "missing": gaps["missing"],
                    "total": gaps["total"]})


@app.route("/api/disk-usage")
def disk_usage_route():
    depth = _int_arg("depth", 1, 1, 2)
    roots = _library_roots(apply_env_secrets(load_config()))
    return jsonify(tools.disk_usage(rows_for_kind(requested_kind()), roots, depth=depth))


@app.route("/api/music/tidy")
def music_tidy():
    library = "music"
    if _TIDY_CACHE["library"] == library and time.time() - _TIDY_CACHE["at"] < 300:
        return jsonify(_TIDY_CACHE["data"])
    rows = rows_for_kind(library)
    names = {}
    albums = {}
    for row in rows:
        artist = str(row.get("artist") or "").strip()
        if artist:
            names.setdefault(tools.norm_title(artist), {}).setdefault(artist, 0)
            names[tools.norm_title(artist)][artist] += 1
        album = str(row.get("album") or "").strip()
        path = row.get("filepath") or ""
        if not album or not path:
            continue
        folder = os.path.dirname(path)
        entry = albums.setdefault((folder, album), {
            "artists": set(), "tracks": 0, "album_artist": "",
            "artwork_url": "", "artist": artist})
        entry["artists"].add(tools.norm_title(artist))
        entry["tracks"] += 1
        entry["album_artist"] = entry["album_artist"] or str(row.get("album_artist") or "")
        entry["artwork_url"] = entry["artwork_url"] or str(row.get("artwork_url") or "")
    variants = [{"key": key, "names": [{"name": n, "count": c} for n, c in
                                       sorted(counts.items(), key=lambda x: -x[1])]}
                for key, counts in names.items() if len(counts) > 1]
    variants.sort(key=lambda v: -sum(n["count"] for n in v["names"]))
    compilations = []
    missing_cover = []
    for (folder, album), entry in sorted(albums.items(), key=lambda x: x[0][1].lower()):
        if len(entry["artists"]) > 1 and not entry["album_artist"]:
            compilations.append({"album": album, "folder": folder,
                                 "artists": len(entry["artists"]), "tracks": entry["tracks"]})
        try:
            present = {name.lower() for name in os.listdir(folder)}
        except OSError:
            continue
        if not present.intersection(COVER_FILE_NAMES) and entry["artwork_url"]:
            missing_cover.append({"album": album, "artist": entry["album_artist"] or entry["artist"],
                                  "folder": folder, "artwork_url": entry["artwork_url"]})
        if len(missing_cover) >= 500:
            break
    data = {"artist_variants": variants[:200], "compilations": compilations[:200],
            "missing_cover": missing_cover}
    _TIDY_CACHE.update({"at": time.time(), "library": library, "data": data})
    return jsonify(data)


def _quarantine_root():
    return os.path.join(DATA_DIR, "quarantine")


def _retention_days():
    try:
        return max(1, min(3650, int(load_config().get("quarantine_retention_days") or 30)))
    except (TypeError, ValueError):
        return 30


@app.route("/api/quarantine/status")
def quarantine_status_route():
    return jsonify(tools.quarantine_status(_quarantine_root(), _retention_days()))


@app.route("/api/quarantine/purge", methods=["POST"])
def quarantine_purge():
    data = request.get_json(silent=True) or {}
    try:
        days = max(0, min(3650, int(data.get("retention_days", _retention_days()))))
    except (TypeError, ValueError):
        days = _retention_days()
    dry_run = not bool(data.get("confirm"))
    result = tools.purge_quarantine(_quarantine_root(), days, dry_run=dry_run)
    if not dry_run:
        DB.log_action("purge", {"count": result.get("purged", 0),
                                "bytes": result.get("bytes", 0), "days": days})
    result.update({"ok": True, "dry_run": dry_run})
    return jsonify(result)


@app.route("/api/cleanup/hardlink", methods=["POST"])
def cleanup_hardlink():
    data = request.get_json(silent=True) or {}
    dry_run = not bool(data.get("confirm"))
    known = {r.get("filepath") for kind in LIBRARY_KINDS for r in rows_for_kind(kind)}
    items, rejected = [], []
    for pair in data.get("pairs") or []:
        keep, dup = str(pair.get("keep") or ""), str(pair.get("dup") or "")
        if not keep or not dup or keep == dup:
            continue
        if keep not in known or dup not in known:
            rejected.append({"dup": dup, "error": "Not a library file"})
            continue
        try:
            size = os.path.getsize(dup)
        except OSError:
            rejected.append({"dup": dup, "error": "File not found"})
            continue
        items.append({"keep": keep, "dup": dup, "bytes": size})
    if dry_run:
        return jsonify({"ok": True, "dry_run": True, "count": len(items),
                        "bytes": sum(i["bytes"] for i in items), "items": items,
                        "failed": rejected})
    done, failed = [], list(rejected)
    for item in items:
        result = tools.hardlink_duplicate(item["keep"], item["dup"])
        if result.get("ok"):
            done.append(item)
        else:
            failed.append({"dup": item["dup"], "error": result.get("error") or "Failed"})
    action_id = DB.log_action("hardlink", {"items": done, "undone": False}) if done else None
    return jsonify({"ok": True, "dry_run": False, "count": len(done),
                    "bytes": sum(i["bytes"] for i in done), "failed": failed,
                    "action_id": action_id})


@app.route("/api/cleanup/hardlink/undo", methods=["POST"])
def cleanup_hardlink_undo():
    data = request.get_json(silent=True) or {}
    action_id = data.get("action_id")
    found = DB.get_action(action_id) if action_id else None
    if not found:
        return jsonify({"ok": False, "message": "Action not found."}), 404
    _kind, detail = found
    if detail.get("undone"):
        return jsonify({"ok": False, "message": "Already undone."}), 400
    restored = 0
    for item in detail.get("items", []):
        if tools.unhardlink(item["dup"], item["keep"]).get("ok"):
            restored += 1
    detail["undone"] = True
    DB.update_action(action_id, detail)
    return jsonify({"ok": True, "restored": restored})


@app.route("/api/cleanup/rename-plan", methods=["POST"])
def cleanup_rename_plan():
    data = request.get_json(silent=True) or {}
    if (data.get("library") or "video") != "video":
        return jsonify({"ok": False, "message": "Renames are for Films & TV."}), 400
    roots = _library_roots(apply_env_secrets(load_config()))
    plan = tools.plan_renames(rows_for_kind("video"), roots)
    return jsonify({"ok": True, "count": len(plan["moves"]), **plan})


@app.route("/api/cleanup/rename", methods=["POST"])
def cleanup_rename():
    data = request.get_json(silent=True) or {}
    dry_run = not bool(data.get("confirm"))
    roots = _library_roots(apply_env_secrets(load_config()))
    known = {row.get("filepath") for row in rows_for_kind("video")}
    safe, rejected = [], []
    for move in data.get("moves") or []:
        src, dst = str(move.get("src") or ""), str(move.get("dst") or "")
        if src not in known:
            rejected.append({"src": src, "error": "Not a Films & TV file"})
            continue
        if not dst or not _under_roots(dst, roots):
            rejected.append({"src": src, "error": "Target is outside the library folders"})
            continue
        sidecars = [{"src": str(s.get("src")), "dst": str(s.get("dst"))}
                    for s in (move.get("sidecars") or [])
                    if isinstance(s, dict) and s.get("src") and s.get("dst")]
        safe.append({"src": src, "dst": dst, "sidecars": sidecars})
    if dry_run:
        return jsonify({"ok": True, "dry_run": True, "count": len(safe),
                        "items": [{"src": m["src"], "dst": m["dst"]} for m in safe],
                        "failed": rejected})
    result = tools.apply_renames(safe)
    for item in result["done"]:
        info = _detach_library_entry(item["src"])
        if info:
            _attach_library_entry(info, item["dst"], recompute=False)
    if result["done"]:
        _recompute_duplicates("video")
    action_id = (DB.log_action("rename", {"done": result["done"], "roots": roots,
                                          "undone": False})
                 if result["done"] else None)
    publish_state()
    return jsonify({"ok": True, "dry_run": False, "count": len(result["done"]),
                    "failed": rejected + result["failed"], "action_id": action_id})


@app.route("/api/cleanup/rename/undo", methods=["POST"])
def cleanup_rename_undo():
    data = request.get_json(silent=True) or {}
    action_id = data.get("action_id")
    found = DB.get_action(action_id) if action_id else None
    if not found:
        return jsonify({"ok": False, "message": "Action not found."}), 404
    _kind, detail = found
    if detail.get("undone"):
        return jsonify({"ok": False, "message": "Already undone."}), 400
    done = detail.get("done", [])
    result = tools.undo_renames(done, roots=detail.get("roots") or [])
    failed_srcs = {f.get("src") for f in result.get("failed", [])}
    for item in done:
        if item["src"] in failed_srcs:
            continue
        info = _detach_library_entry(item["dst"])
        if info:
            _attach_library_entry(info, item["src"], recompute=False)
    _recompute_duplicates("video")
    detail["undone"] = True
    DB.update_action(action_id, detail)
    publish_state()
    return jsonify({"ok": True, "restored": result.get("restored", 0),
                    "failed": result.get("failed", [])})


@app.route("/api/cleanup/archive", methods=["POST"])
def cleanup_archive():
    data = request.get_json(silent=True) or {}
    dest = str(data.get("dest") or "").strip()
    dry_run = not bool(data.get("confirm"))
    if not dest or not os.path.isdir(dest):
        return jsonify({"ok": False, "message": "Choose an existing archive folder."}), 400
    roots = _library_roots(apply_env_secrets(load_config()))
    items, rejected = [], []
    for path in data.get("paths") or []:
        path = str(path)
        kind, row = _find_row_any(path)
        if row is None:
            rejected.append({"src": path, "error": "Not a library file"})
            continue
        root = _root_for(path, roots)
        rel = os.path.relpath(path, root) if root else os.path.basename(path)
        base = os.path.basename(root.rstrip("\\/")) if root else "Archive"
        items.append({"src": path, "dst": os.path.join(dest, base, rel),
                      "bytes": int(row.get("file_size") or 0)})
    if dry_run:
        return jsonify({"ok": True, "dry_run": True, "count": len(items),
                        "bytes": sum(i["bytes"] for i in items), "items": items,
                        "failed": rejected})
    moves, failed = [], list(rejected)
    for item in items:
        result = tools.archive_copy(item["src"], item["dst"], remove_source=True)
        if not result.get("ok"):
            failed.append({"src": item["src"], "error": result.get("error") or "Copy failed"})
            continue
        info = _detach_library_entry(item["src"]) or {}
        moves.append({"src": item["src"], "dst": item["dst"], "bytes": item["bytes"],
                      "info": info})
    action_id = DB.log_action("archive", {"moves": moves, "undone": False}) if moves else None
    publish_state()
    return jsonify({"ok": True, "dry_run": False, "count": len(moves),
                    "bytes": sum(m["bytes"] for m in moves), "failed": failed,
                    "action_id": action_id})


@app.route("/api/cleanup/archive/undo", methods=["POST"])
def cleanup_archive_undo():
    data = request.get_json(silent=True) or {}
    action_id = data.get("action_id")
    found = DB.get_action(action_id) if action_id else None
    if not found:
        return jsonify({"ok": False, "message": "Action not found."}), 404
    _kind, detail = found
    if detail.get("undone"):
        return jsonify({"ok": False, "message": "Already undone."}), 400
    restored, failed = 0, []
    for move in detail.get("moves", []):
        result = tools.archive_restore(move["dst"], move["src"])
        if not result.get("ok"):
            failed.append({"src": move["src"], "error": result.get("error") or "Restore failed"})
            continue
        restored += 1
        info = move.get("info") or {}
        if info.get("kind"):
            _attach_library_entry(info, move["src"], recompute=True)
    detail["undone"] = True
    DB.update_action(action_id, detail)
    publish_state()
    return jsonify({"ok": True, "restored": restored, "failed": failed})


@app.route("/api/music/cover-art", methods=["POST"])
def music_cover_art():
    data = request.get_json(silent=True) or {}
    dry_run = not bool(data.get("confirm"))
    roots = _library_roots(apply_env_secrets(load_config()))
    items, failed = [], []
    for album in data.get("albums") or []:
        folder = str(album.get("folder") or "")
        url = str(album.get("artwork_url") or "")
        if not folder or not os.path.isdir(folder):
            failed.append({"folder": folder, "error": "Folder not found"})
        elif not url.startswith(("http://", "https://")):
            failed.append({"folder": folder, "error": "No artwork URL"})
        elif not _under_roots(folder, roots):
            failed.append({"folder": folder, "error": "Outside library folders"})
        elif any(os.path.exists(os.path.join(folder, name)) for name in COVER_FILE_NAMES):
            failed.append({"folder": folder, "error": "Cover art already exists"})
        else:
            items.append({"folder": folder, "url": url,
                          "target": os.path.join(folder, "folder.jpg")})
    if dry_run:
        return jsonify({"ok": True, "dry_run": True, "count": len(items),
                        "items": [{"folder": i["folder"], "target": i["target"]} for i in items],
                        "failed": failed})
    created = []
    for item in items:
        try:
            response = requests.get(item["url"], timeout=20)
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "")
            if not content_type.startswith("image/") or not response.content \
                    or len(response.content) > 15_000_000:
                raise ValueError("Artwork is not a usable image")
            target = item["target"]
            if "png" in content_type:
                target = os.path.join(item["folder"], "folder.png")
            with open(target, "xb") as handle:
                handle.write(response.content)
            created.append(target)
        except (requests.RequestException, OSError, ValueError) as exc:
            failed.append({"folder": item["folder"], "error": str(exc)})
    action_id = DB.log_action("cover-art", {"created": created, "undone": False}) \
        if created else None
    return jsonify({"ok": True, "dry_run": False, "saved": len(created),
                    "failed": failed, "action_id": action_id})


@app.route("/api/music/cover-art/undo", methods=["POST"])
def music_cover_art_undo():
    data = request.get_json(silent=True) or {}
    action_id = data.get("action_id")
    found = DB.get_action(action_id) if action_id else None
    if not found:
        return jsonify({"ok": False, "message": "Action not found."}), 404
    _kind, detail = found
    if detail.get("undone"):
        return jsonify({"ok": False, "message": "Already undone."}), 400
    restored = 0
    for path in detail.get("created", []):
        try:
            if os.path.isfile(path):
                os.remove(path)
                restored += 1
        except OSError:
            continue
    detail["undone"] = True
    DB.update_action(action_id, detail)
    return jsonify({"ok": True, "restored": restored})


_ALBUM_TRACKS_CACHE = {}


@app.route("/api/albums/tracks")
def album_tracks():
    """MusicBrainz tracklist for an album, for missing-track checks (cached)."""
    album = request.args.get("album", "")
    artist = request.args.get("artist", "")
    if not album:
        return jsonify({"tracks": [], "error": "album required"}), 400
    cache_key = (album.strip().lower(), artist.strip().lower())
    if cache_key in _ALBUM_TRACKS_CACHE:
        return jsonify(_ALBUM_TRACKS_CACHE[cache_key])
    query = f'release:"{album}"'
    if artist:
        query += f' AND artist:"{artist}"'
    payload = http_json(
        "https://musicbrainz.org/ws/2/release/",
        params={"query": query, "fmt": "json", "limit": 3},
        headers={"User-Agent": "StreamCheck/2.1 (local-media checker)"},
        timeout=15, retries=3,
    )
    releases = (payload or {}).get("releases") or []
    release = next((r for r in releases
                    if normalise_title(r.get("title", "")) == normalise_title(album)), None)
    if release is None and releases:
        release = releases[0]
    if not release:
        return jsonify({"tracks": [], "error": "Release not found on MusicBrainz"})
    detail = http_json(
        f"https://musicbrainz.org/ws/2/release/{release.get('id','')}",
        params={"fmt": "json", "inc": "recordings"},
        headers={"User-Agent": "StreamCheck/2.1 (local-media checker)"},
        timeout=15, retries=3,
    )
    tracks = []
    for media in (detail or {}).get("media") or []:
        for track in media.get("tracks") or []:
            recording = track.get("recording") or {}
            tracks.append({
                "number": str(track.get("number", "")),
                "title": recording.get("title") or track.get("title", ""),
                "duration_sec": int((recording.get("length") or track.get("length") or 0) / 1000),
            })
    payload = {"tracks": tracks, "release": release.get("title", album),
               "url": f"https://musicbrainz.org/release/{release.get('id','')}",
               "source": "MusicBrainz"}
    if tracks:
        _ALBUM_TRACKS_CACHE[cache_key] = payload
    return jsonify(payload)


@app.route("/api/audiobooks/chapters")
def audiobook_chapters():
    title = request.args.get("title", "")
    for row in AUDIOBOOK_ROWS:
        if row.get("title") == title or row.get("matched") == title:
            return jsonify({
                "title": row.get("title", ""), "author": row.get("author", ""),
                "chapters": int(row.get("chapters") or 0),
                "gaps": row.get("chapter_gaps", []),
                "files": row.get("book_files", []),
                "duration_sec": int(row.get("duration_sec") or 0),
            })
    return jsonify({"error": "Audiobook not found in current scan"}), 404


ARTWORK_HOSTS = (
    "image.tmdb.org", "mzstatic.com", "dzcdn.net", "deezer.com",
    "googleusercontent.com", "books.google.com", "covers.openlibrary.org",
    "openlibrary.org", "i.ytimg.com",
)
ARTWORK_DIR = os.path.join(DATA_DIR, "artwork")


def _artwork_allowed(url):
    try:
        parsed = urlparse(url or "")
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(
        host == suffix or host.endswith("." + suffix) for suffix in ARTWORK_HOSTS)


@app.route("/api/artwork")
def artwork_proxy():
    url = request.args.get("u", "")
    if not _artwork_allowed(url):
        return jsonify({"ok": False, "message": "Artwork host not allowed."}), 400
    os.makedirs(ARTWORK_DIR, exist_ok=True)
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    bin_path = os.path.join(ARTWORK_DIR, digest + ".bin")
    type_path = os.path.join(ARTWORK_DIR, digest + ".type")
    if os.path.isfile(bin_path) and os.path.isfile(type_path):
        try:
            with open(bin_path, "rb") as fh:
                data = fh.read()
            with open(type_path, "r", encoding="utf-8") as fh:
                ctype = fh.read().strip() or "image/jpeg"
            return Response(data, mimetype=ctype)
        except OSError:
            pass
    try:
        resp = requests.get(url, timeout=15,
                            headers={"User-Agent": "StreamCheck/2.1"})
    except requests.RequestException:
        return jsonify({"ok": False, "message": "Artwork fetch failed."}), 502
    if resp.status_code != 200 or not resp.content:
        return jsonify({"ok": False, "message": "Artwork not found."}), 502
    ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
    tmp_path = f"{bin_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(resp.content)
        os.replace(tmp_path, bin_path)
        with open(type_path, "w", encoding="utf-8") as fh:
            fh.write(ctype)
    except OSError:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
    return Response(resp.content, mimetype=ctype)


@app.route("/api/db/export")
def db_export():
    try:
        data = DB.export_bytes()
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500
    return Response(data, mimetype="application/octet-stream",
                    headers={"Content-Disposition": "attachment; filename=streamcheck.db"})


@app.route("/api/errors")
def error_log():
    try:
        with open(LOG_PATH, "r", encoding="utf-8") as fh:
            lines = fh.readlines()[-500:]
    except OSError:
        lines = []
    return jsonify({"path": LOG_PATH, "lines": lines})


@app.route("/api/imdb/status")
def imdb_status():
    path = os.path.join(IMDB_DIR, "title.basics.tsv.gz")
    exists = os.path.isfile(path)
    return jsonify({
        "installed": exists,
        "path": path,
        "size_mb": os.path.getsize(path) / 1024 ** 2 if exists else 0,
        "indexed": IMDB_META["count"],
        "loaded": IMDB_META["loaded"],
    })


@app.route("/api/imdb/download", methods=["POST"])
def imdb_download():
    with STATE_LOCK:
        if STATE["scanning"]:
            return jsonify({"ok": False, "message": "Wait for the scan to finish"}), 409

    def worker():
        url = "https://datasets.imdbws.com/title.basics.tsv.gz"
        target = os.path.join(IMDB_DIR, "title.basics.tsv.gz")
        temp = target + ".part"
        try:
            with STATE_LOCK:
                STATE["message"] = "Downloading IMDb dataset…"
            publish_state()
            with requests.get(url, stream=True, timeout=60) as response:
                response.raise_for_status()
                with open(temp, "wb") as fh:
                    for chunk in response.iter_content(chunk_size=1 << 20):
                        if chunk:
                            fh.write(chunk)
            os.replace(temp, target)
            IMDB_META.update(loaded=False, count=0)
            load_imdb_index()
            add_error(f"IMDb dataset ready: {IMDB_META['count']} titles")
            with STATE_LOCK:
                STATE["message"] = f"IMDb dataset ready — {IMDB_META['count']} titles"
        except Exception as exc:
            try:
                os.remove(temp)
            except OSError:
                pass
            add_error(f"IMDb download failed: {exc}")
            with STATE_LOCK:
                STATE["message"] = f"IMDb download failed: {exc}"
        publish_state()

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/shows/episodes")
def show_episodes():
    title = request.args.get("title", "")
    season = request.args.get("season", "")
    if not title:
        return jsonify({"error": "title required"}), 400
    tv = tvmaze_lookup(title)
    if not tv or not tv.get("id"):
        return jsonify({"episodes": [], "error": "Show not found on TVmaze"})
    try:
        url = f"https://api.tvmaze.com/shows/{tv['id']}/episodes"
        params = {"season": season} if season else None
        response = engine._request_with_retry(url, params=params)
        response.raise_for_status()
        episodes = [{
            "season": item.get("season"),
            "number": item.get("number"),
            "name": item.get("name", ""),
            "airdate": item.get("airdate", ""),
        } for item in response.json()]
        return jsonify({"episodes": episodes, "source": "TVmaze"})
    except Exception as exc:
        return jsonify({"episodes": [], "error": str(exc)})


@app.route("/api/rematch", methods=["POST"])
def rematch():
    data = request.get_json(force=True)
    path = data.get("filepath", "")
    cfg = apply_env_secrets(load_config())
    kind = str(data.get("library") or "").lower()
    if kind not in LIBRARY_KINDS:
        kind = "video"
        for candidate_kind, store in (
            ("music", MUSIC_ROWS), ("audiobook", AUDIOBOOK_ROWS), ("comic", COMIC_ROWS),
        ):
            if any(r["filepath"] == path for r in store):
                kind = candidate_kind
                break
    try:
        if kind == "music":
            local = read_audio_metadata(path)
            if data.get("title"):
                local["title"] = data["title"]
            if data.get("artist"):
                local["artist"] = data["artist"]
            CURRENT_CFG["cfg"] = cfg
            match = match_music_track(local, cfg)
            for row in MUSIC_ROWS:
                if row["filepath"] == path:
                    fresh = build_music_row(local, match, cfg, previous=row)
                    row.update({k: v for k, v in fresh.items()
                                if k not in ("first_seen",)})
                    _mark_library_duplicates(MUSIC_ROWS, "music")
                    entry = MUSIC_CACHE.get(path)
                    if isinstance(entry, dict):
                        entry["row"] = dict(row)
                        _save_library_cache("music")
                    return jsonify({"ok": True, "matched": row["matched"]})
            return jsonify({"ok": False, "message": "Row not found"})
        if kind == "audiobook":
            folder = cfg.get("folder", "")
            files = []
            target = next((r for r in AUDIOBOOK_ROWS if r["filepath"] == path), None)
            if target:
                folder = path if os.path.isdir(path) else os.path.dirname(path)
                files = target.get("book_files", [])
            metas = [read_audio_metadata(p) for p in files] if files else []
            books = group_audiobooks(metas, folder) if metas else []
            book = next((b for b in books if b["filepath"] == path), books[0] if books else None)
            if book is None:
                return jsonify({"ok": False, "message": "Audiobook files not found"})
            if data.get("title"):
                book["title"] = data["title"]
            if data.get("artist"):
                book["author"] = data["artist"]
            CURRENT_CFG["cfg"] = cfg
            match = match_audiobook(book, cfg)
            if target is not None:
                fresh = build_audiobook_row(book, match, cfg, previous=target)
                target.update({k: v for k, v in fresh.items() if k != "first_seen"})
                _mark_library_duplicates(AUDIOBOOK_ROWS, "audiobook")
                entry = AUDIOBOOK_CACHE.get(path)
                if isinstance(entry, dict):
                    entry["row"] = dict(target)
                    _save_library_cache("audiobook")
                return jsonify({"ok": True, "matched": target["matched"]})
            return jsonify({"ok": False, "message": "Row not found"})
        if kind == "comic":
            meta = read_comic_metadata(path)
            if data.get("title"):
                parsed = parse_comic_filename(data["title"], meta.get("series", ""))
                meta["series"] = parsed["series"] or meta["series"]
                meta["number"] = parsed["number"] or meta["number"]
            CURRENT_CFG["cfg"] = cfg
            match = match_comic(meta, cfg)
            for row in COMIC_ROWS:
                if row["filepath"] == path:
                    fresh = build_comic_row(meta, match, cfg, previous=row)
                    row.update({k: v for k, v in fresh.items() if k != "first_seen"})
                    _mark_library_duplicates(COMIC_ROWS, "comic")
                    entry = COMIC_CACHE.get(path)
                    if isinstance(entry, dict):
                        entry["row"] = dict(row)
                        _save_library_cache("comic")
                    return jsonify({"ok": True, "matched": row["matched"]})
            return jsonify({"ok": False, "message": "Row not found"})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)})

    media_type = "tv" if data.get("type") == "TV" else "movie"
    try:
        match = enhanced_search(
            cfg.get("api_key", ""), data.get("title", ""), media_type,
            filepath=path,
        )
        if not match or not match.get("id"):
            return jsonify({"ok": False, "message": "No match found"})
        region = (cfg.get("region") or "GB").upper()
        info = engine.get_watch_providers(
            cfg.get("api_key", ""), media_type, match["id"], region
        )
        for row in engine.all_results:
            if row["filepath"] == path:
                matched = match["title"] + (f" ({match['year']})" if match.get("year") else "")
                row.update({
                    "matched": matched, "providers": info["description"],
                    "provider_names": info["names"],
                    "streaming_names": info.get("streaming_names", []),
                    "rent_buy_names": info.get("rent_buy_names", []),
                    "on_streaming": info["streaming"], "url": info.get("url", ""),
                    "service_links": engine._service_links(
                        match.get("title", ""), media_type, region,
                        info.get("streaming_names", []),
                    ),
                    "tmdb_id": match.get("id"),
                    "match_confidence": match.get("confidence", 0),
                    "needs_review": bool(match.get("needs_review")),
                    "change": "", "is_new": False,
                })
                engine._mark_duplicates()
                return jsonify({"ok": True, "matched": matched})
        return jsonify({"ok": False, "message": "Row not found"})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)})


# ---------------------------------------------------------------------------
# Frontend is served from templates/index.html + static/app.css/app.js
# (Flask's default template/static folders next to this file).
# ---------------------------------------------------------------------------
TMDB_LIMITER.configure(load_config().get("requests_per_minute", 240))
restore_cached_results()
publish_state()   # give SSE clients an immediate snapshot on connect
start_scheduler()

def cli():
    """Console entry point (`streamcheck-web`, see pyproject.toml)."""
    print(f"StreamCheck Web running at http://{HOST}:{PORT}")
    if TOKEN:
        print("Token auth enabled — open with ?token=YOUR_TOKEN")
    url = f"http://{HOST}:{PORT}" + (f"/?token={TOKEN}" if TOKEN else "")
    threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    if HAVE_WAITRESS:
        waitress.serve(app, host=HOST, port=PORT, threads=32)
    else:
        app.run(host=HOST, port=PORT, debug=False, threaded=True)


if __name__ == "__main__":
    cli()
