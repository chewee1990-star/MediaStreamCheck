"""Provider response parsers + the shared cached-search client.

Search/request plumbing lives in StreamCheckWeb (it owns the DB-backed
lookup cache and rate limiting); the parsers here are pure payload ->
candidate-list functions, and ProviderClient formalises the cached-search
pattern (hit -> return, miss -> fetch, transient failure -> never cached).
"""

from streamcheck_metadata import _parse_year


class ProviderClient:
    """Cached provider search: lookup cache in front of a fetch callable.

    ``fetch()`` returns a candidate list on success (possibly empty, which
    is cached) or ``None`` on transient failure (never cached, retried
    next scan).
    """

    def __init__(self, lookup_get, lookup_set):
        self._get = lookup_get
        self._set = lookup_set

    def cached(self, name, key, ttl, fetch):
        cached = self._get(name, key, ttl)
        if cached is not None:
            return cached
        result = fetch()
        if result is None:
            return []
        self._set(name, key, result)
        return result


def parse_spotify_tracks(payload):
    items = ((payload or {}).get("tracks") or {}).get("items") or []
    out = []
    for item in items:
        images = ((item.get("album") or {}).get("images") or [])
        out.append({
            "title": item.get("name", ""),
            "artist": ", ".join(a.get("name", "") for a in item.get("artists") or []),
            "album": (item.get("album") or {}).get("name", ""),
            "duration_sec": int((item.get("duration_ms") or 0) / 1000),
            "year": _parse_year((item.get("album") or {}).get("release_date", "")),
            "url": (item.get("external_urls") or {}).get("spotify", ""),
            "external_id": item.get("id", ""),
            "artwork_url": images[0].get("url", "") if images else "",
            "preview_url": item.get("preview_url", "") or "",
        })
    return out


def parse_deezer_tracks(payload):
    out = []
    for item in (payload or {}).get("data") or []:
        album = item.get("album") or {}
        out.append({
            "title": item.get("title", ""), "artist": (item.get("artist") or {}).get("name", ""),
            "album": album.get("title", ""), "duration_sec": int(item.get("duration") or 0),
            "year": _parse_year(album.get("release_date", "")),
            "url": item.get("link", ""), "external_id": str(item.get("id", "")),
            "artwork_url": album.get("cover_xl") or album.get("cover_big") or "",
            "preview_url": item.get("preview", "") or "",
            "isrc": item.get("isrc", ""),
        })
    return out


def parse_itunes_songs(payload):
    out = []
    for item in (payload or {}).get("results") or []:
        artwork = item.get("artworkUrl100", "").replace("100x100bb.jpg", "600x600bb.jpg")
        out.append({
            "title": item.get("trackName", ""), "artist": item.get("artistName", ""),
            "album": item.get("collectionName", ""),
            "duration_sec": int((item.get("trackTimeMillis") or 0) / 1000),
            "year": _parse_year(item.get("releaseDate", "")),
            "url": item.get("trackViewUrl", ""), "external_id": str(item.get("trackId", "")),
            "artwork_url": artwork, "preview_url": item.get("previewUrl", "") or "",
        })
    return out


def parse_musicbrainz_recordings(payload):
    out = []
    for item in (payload or {}).get("recordings") or []:
        credits = item.get("artist-credit") or []
        artist = ""
        if credits:
            first = credits[0]
            artist = first.get("name") or (first.get("artist") or {}).get("name", "")
        isrcs = item.get("isrcs") or []
        releases = item.get("releases") or []
        out.append({
            "title": item.get("title", ""), "artist": artist,
            "album": (releases[0].get("title", "") if releases else ""),
            "duration_sec": int((item.get("length") or 0) / 1000),
            "year": _parse_year(item.get("first-release-date", "")),
            "url": f"https://musicbrainz.org/recording/{item.get('id','')}",
            "external_id": item.get("id", ""),
            "isrc": isrcs[0] if isrcs else "",
        })
    return out


def parse_spotify_audiobooks(payload):
    items = ((payload or {}).get("audiobooks") or {}).get("items") or []
    out = []
    for item in items:
        images = item.get("images") or []
        authors = item.get("authors") or []
        out.append({
            "title": item.get("name", ""),
            "artist": authors[0].get("name", "") if authors else "",
            "album": item.get("publisher", ""),
            "url": (item.get("external_urls") or {}).get("spotify", ""),
            "external_id": item.get("id", ""),
            "artwork_url": images[0].get("url", "") if images else "",
            "duration_sec": int((item.get("total_hours") or 0) * 3600)
            + int((item.get("total_minutes") or 0) * 60),
        })
    return out


def parse_google_books(payload):
    out = []
    for item in (payload or {}).get("items") or []:
        info = item.get("volumeInfo") or {}
        identifiers = {}
        for entry in info.get("industryIdentifiers") or []:
            identifiers[entry.get("type", "")] = entry.get("identifier", "")
        out.append({
            "title": info.get("title", ""), "artist": (info.get("authors") or [""])[0],
            "publisher": info.get("publisher", ""),
            "year": _parse_year(info.get("publishedDate", "")),
            "url": item.get("selfLink", "") or info.get("infoLink", ""),
            "info_url": info.get("infoLink", ""),
            "external_id": item.get("id", ""),
            "isbn13": identifiers.get("ISBN_13", ""), "isbn10": identifiers.get("ISBN_10", ""),
            "artwork_url": ((info.get("imageLinks") or {}).get("thumbnail", "")
                            .replace("http://", "https://")),
            "description": info.get("description", ""),
        })
    return out


def parse_open_library(payload):
    out = []
    for doc in (payload or {}).get("docs") or []:
        cover_id = doc.get("cover_i")
        out.append({
            "title": doc.get("title", ""),
            "artist": (doc.get("author_name") or [""])[0],
            "year": int(doc.get("first_publish_year") or 0),
            "isbn": (doc.get("isbn") or [""])[0],
            "external_id": doc.get("key", ""),
            "url": f"https://openlibrary.org{doc.get('key','')}" if doc.get("key") else "",
            "artwork_url": f"https://covers.openlibrary.org/b/id/{cover_id}-L.jpg" if cover_id else "",
        })
    return out


def parse_comicvine_issues(payload):
    out = []
    for item in (payload or {}).get("results") or []:
        volume = item.get("volume") or {}
        out.append({
            "title": item.get("name", ""), "series": volume.get("name", ""),
            "number": str(item.get("issue_number", "")),
            "publisher": (item.get("publisher") or {}).get("name", ""),
            "year": _parse_year(item.get("cover_date", "") or item.get("store_date", "")),
            "url": item.get("site_detail_url", ""),
            "external_id": str(item.get("id", "")),
            "artwork_url": (item.get("image") or {}).get("original_url", ""),
        })
    return out


