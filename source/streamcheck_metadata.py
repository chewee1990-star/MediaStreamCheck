"""Audiobook/music/comic metadata extraction (tags, folders, ComicInfo).

Extracted from StreamCheckWeb.py.  All functions are pure file readers:
mutagen is used when available, with ffprobe and filename/folder parsing
as fallbacks, so the module works without any of them installed.
"""

import json
import os
import re
import subprocess
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter

try:
    import mutagen
    HAVE_MUTAGEN = True
except ImportError:  # pragma: no cover
    HAVE_MUTAGEN = False


ARTICLES = re.compile(r"^(the|a|an)\s+", re.IGNORECASE)


def normalise_title(title):
    text = unicodedata.normalize("NFKD", str(title or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"[^\w\s]+", " ", text)
    text = ARTICLES.sub("", text.strip())
    return re.sub(r"\s+", " ", text).strip()


def shutil_which(name):
    import shutil
    return shutil.which(name)


def _first_text(values):
    if values is None:
        return ""
    if isinstance(values, (list, tuple)):
        for value in values:
            text = _first_text(value)
            if text:
                return text
        return ""
    return str(values).strip()


def _tag_value(tags, *keys):
    if not tags:
        return ""
    lowered = {str(k).lower(): v for k, v in dict(tags).items()}
    for key in keys:
        if key.lower() in lowered:
            text = _first_text(lowered[key.lower()])
            if text:
                return text
    return ""


def _parse_track_number(text):
    match = re.search(r"(\d+)", str(text or ""))
    return int(match.group(1)) if match else 0


def _parse_year(text):
    match = re.search(r"\b(19\d{2}|20\d{2})\b", str(text or ""))
    return int(match.group(1)) if match else 0


def parse_music_filename(filename, parent="", grandparent=""):
    """Fallback 'Artist - Title', '01 - Artist - Title' parsing."""
    stem = os.path.splitext(os.path.basename(filename))[0]
    stem = re.sub(r"\[(?:320|256|192|128) ?kbps\]", "", stem, flags=re.I)
    stem = re.sub(r"\s+", " ", stem).strip()
    track_no = 0
    match = re.match(r"^(\d{1,3})[.\s_-]+(.+)$", stem)
    rest = stem
    if match:
        track_no = int(match.group(1))
        rest = match.group(2).strip(" -_")
    artist, title = "", rest
    parts = re.split(r"\s+-\s+", rest, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        artist, title = parts[0].strip(), parts[1].strip()
    title = re.sub(r"\s+", " ", title).strip(" -_")
    return {
        "title": title, "artist": artist or grandparent or "",
        "album": parent or "", "track_no": track_no,
        "year": _parse_year(stem),
    }


def ffprobe_metadata(path):
    """Tags/duration via ffprobe (already used for video tags)."""
    if not shutil_which("ffprobe"):
        return {}
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", path],
            capture_output=True, text=True, timeout=12,
        )
        data = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    fmt = data.get("format") or {}
    tags = fmt.get("tags") or {}
    stream = (data.get("streams") or [{}])[0]
    duration = 0
    try:
        duration = int(float(fmt.get("duration") or stream.get("duration") or 0))
    except (TypeError, ValueError):
        duration = 0
    return {
        "tags": tags, "duration_sec": duration,
        "codec": stream.get("codec_name", ""),
        "bitrate": int(fmt.get("bit_rate") or stream.get("bit_rate") or 0),
    }


def read_audio_metadata(path):
    """Unified track metadata: mutagen first, then ffprobe, then filename."""
    meta = {
        "filepath": path, "title": "", "artist": "", "album": "",
        "album_artist": "", "composer": "", "author": "", "narrator": "",
        "series": "", "series_index": "", "publisher": "", "year": 0,
        "track_no": 0, "disc_no": 0, "genre": "", "isrc": "", "asin": "",
        "isbn": "", "duration_sec": 0, "bitrate": 0, "codec": "",
        "audio_format": os.path.splitext(path)[1].lower().lstrip(".").upper(),
        "description": "", "has_cover": False,
    }
    parent = os.path.basename(os.path.dirname(os.path.abspath(path)))
    grandparent = os.path.basename(os.path.dirname(
        os.path.dirname(os.path.abspath(path))
    ))

    if HAVE_MUTAGEN:
        try:
            audio = mutagen.File(path)
            if audio is not None:
                tags = audio.tags or {}
                meta["title"] = _tag_value(tags, "title", "TIT2", "©nam")
                meta["artist"] = _tag_value(tags, "artist", "TPE1", "©ART", "aART")
                meta["album_artist"] = _tag_value(tags, "albumartist", "album artist", "TPE2", "aART")
                meta["album"] = _tag_value(tags, "album", "TALB", "©alb")
                meta["composer"] = _tag_value(tags, "composer", "TCOM", "©wrt")
                meta["author"] = _tag_value(tags, "author", "TCM", "writer", "©aut")
                meta["narrator"] = _tag_value(tags, "narrator", "TCR", "readBy", "©narr")
                meta["series"] = _tag_value(tags, "series", "TIT1", "series")
                meta["series_index"] = _tag_value(tags, "series_index", "seriesindex", "TSI2")
                meta["publisher"] = _tag_value(tags, "publisher", "TPUB", "©pub")
                meta["genre"] = _tag_value(tags, "genre", "TCON", "©gen")
                meta["isrc"] = _tag_value(tags, "isrc", "TSRC")
                meta["asin"] = _tag_value(tags, "asin", "ASIN")
                meta["isbn"] = _tag_value(tags, "isbn", "ISBN")
                meta["description"] = _tag_value(tags, "description", "comment", "COMM", "desc", "©cmt")
                meta["year"] = _parse_year(_tag_value(
                    tags, "date", "year", "TYER", "TDRC", "©day"
                ))
                meta["track_no"] = _parse_track_number(_tag_value(
                    tags, "tracknumber", "track", "TRCK", "trkn"
                ))
                meta["disc_no"] = _parse_track_number(_tag_value(
                    tags, "discnumber", "disc", "TPOS", "disk"
                ))
                try:
                    meta["duration_sec"] = int(getattr(audio.info, "length", 0) or 0)
                except Exception:
                    meta["duration_sec"] = 0
                try:
                    meta["bitrate"] = int(getattr(audio.info, "bitrate", 0) or 0)
                except Exception:
                    meta["bitrate"] = 0
                pictures = _tag_value(tags, "APIC", "covr", "picture")
                meta["has_cover"] = bool(pictures)
        except Exception:
            pass

    if not meta["title"] or not meta["duration_sec"]:
        probe = ffprobe_metadata(path)
        tags = probe.get("tags") or {}
        if tags:
            meta["title"] = meta["title"] or _tag_value(tags, "title")
            meta["artist"] = meta["artist"] or _tag_value(tags, "artist")
            meta["album"] = meta["album"] or _tag_value(tags, "album")
            meta["album_artist"] = meta["album_artist"] or _tag_value(
                tags, "album_artist", "album artist")
            meta["composer"] = meta["composer"] or _tag_value(tags, "composer")
            meta["author"] = meta["author"] or _tag_value(tags, "author")
            meta["narrator"] = meta["narrator"] or _tag_value(tags, "narrator", "readby")
            meta["series"] = meta["series"] or _tag_value(tags, "series")
            meta["publisher"] = meta["publisher"] or _tag_value(tags, "publisher")
            meta["genre"] = meta["genre"] or _tag_value(tags, "genre")
            meta["isrc"] = meta["isrc"] or _tag_value(tags, "isrc")
            meta["asin"] = meta["asin"] or _tag_value(tags, "asin")
            meta["isbn"] = meta["isbn"] or _tag_value(tags, "isbn")
            meta["description"] = meta["description"] or _tag_value(tags, "description", "comment")
            meta["year"] = meta["year"] or _parse_year(_tag_value(
                tags, "date", "year"))
            meta["track_no"] = meta["track_no"] or _parse_track_number(
                _tag_value(tags, "track"))
            meta["disc_no"] = meta["disc_no"] or _parse_track_number(
                _tag_value(tags, "disc", "disc_number"))
        meta["duration_sec"] = meta["duration_sec"] or probe.get("duration_sec", 0)
        meta["bitrate"] = meta["bitrate"] or probe.get("bitrate", 0)
        meta["codec"] = meta["codec"] or probe.get("codec", "")

    fallback = parse_music_filename(path, parent, grandparent)
    meta["title"] = meta["title"] or fallback["title"]
    meta["artist"] = meta["artist"] or meta["album_artist"] or fallback["artist"]
    meta["album"] = meta["album"] or fallback["album"]
    meta["year"] = meta["year"] or fallback["year"]
    meta["track_no"] = meta["track_no"] or fallback["track_no"]
    try:
        meta["file_size"] = os.path.getsize(path)
    except OSError:
        meta["file_size"] = 0
    meta["isrc"] = re.sub(r"[^A-Z0-9]", "", str(meta["isrc"]).upper())
    meta["asin"] = str(meta["asin"]).strip()
    meta["isbn"] = re.sub(r"[^0-9Xx]", "", str(meta["isbn"]))
    return meta


def clean_book_title(text):
    text = re.sub(r"\[(?:unabridged|abridged)\]", "", str(text or ""), flags=re.I)
    text = re.sub(r"\(\s*(unabridged|abridged)\s*\)", "", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip(" -_")


def parse_audiobook_folder_name(name):
    """'Author - Series #2 Title' / 'Title (Author)' folder heuristics."""
    text = clean_book_title(os.path.basename(str(name or "")))
    series, index = "", ""
    match = re.search(r"\(([^()]+?)(?:,?\s*#?(\d+(?:\.\d+)?))?\)\s*$", text)
    if match and match.group(1) and len(match.group(1)) < 60:
        series = match.group(1).strip()
        index = match.group(2) or ""
        text = text[:match.start()].strip()
    return text, series, index


def group_audiobooks(metas, scan_root=""):
    """Group chapter files into one record per book (folder/album/single file)."""
    by_parent = Counter(os.path.dirname(m["filepath"]) for m in metas)
    groups = {}
    for meta in metas:
        path = meta["filepath"]
        parent = os.path.dirname(path)
        if meta.get("album") and meta.get("artist") and by_parent[parent] >= 1 \
                and meta.get("asin"):
            key = ("asin", meta["asin"])
        elif by_parent[parent] >= 2:
            key = ("dir", parent)
        elif meta.get("album"):
            key = ("album", normalise_title(meta.get("author") or meta.get("artist", "")),
                   normalise_title(meta["album"]))
        else:
            key = ("file", path)
        group = groups.setdefault(key, {
            "files": [], "metas": [], "parent": parent,
        })
        group["files"].append(path)
        group["metas"].append(meta)

    books = []
    root_abs = os.path.abspath(scan_root) if scan_root else ""
    for group in groups.values():
        metas = sorted(
            group["metas"],
            key=lambda m: (m.get("disc_no") or 0, m.get("track_no") or 0, m["filepath"].lower()),
        )
        first = metas[0]
        parent = group["parent"]
        title = first.get("album") or ""
        author = first.get("author") or first.get("artist") or first.get("album_artist") or ""
        narrator = first.get("narrator") or ""
        series = first.get("series") or ""
        series_index = first.get("series_index") or ""

        if len(metas) == 1 and by_parent[parent] == 1:
            # Single-file book: prefer embedded title over chapter-style names.
            title = title or clean_book_title(first.get("title", ""))
            if not author and os.path.abspath(parent) != root_abs:
                cand = os.path.basename(parent)
                if normalise_title(cand) != normalise_title(first.get("album", "")):
                    author = cand
        else:
            folder_title, folder_series, folder_index = parse_audiobook_folder_name(parent)
            title = clean_book_title(title) or folder_title
            series = series or folder_series
            series_index = series_index or folder_index
            if not author:
                grand = os.path.basename(os.path.dirname(parent))
                if grand and os.path.abspath(os.path.dirname(parent)) != root_abs:
                    author = grand
            if not title:
                title = os.path.basename(parent)

        years = [m["year"] for m in metas if m.get("year")]
        isbns = [m["isbn"] for m in metas if m.get("isbn")]
        asins = [m["asin"] for m in metas if m.get("asin")]
        books.append({
            "title": clean_book_title(title), "author": author,
            "narrator": narrator, "series": series, "series_index": series_index,
            "publisher": first.get("publisher", ""),
            "year": years[0] if years else 0,
            "isbn": isbns[0] if isbns else "", "asin": asins[0] if asins else "",
            "files": [m["filepath"] for m in metas],
            "chapters": len(metas),
            "duration_sec": sum(int(m.get("duration_sec") or 0) for m in metas),
            "file_size": sum(int(m.get("file_size") or 0) for m in metas),
            "description": first.get("description", ""),
            "filepath": parent if len(metas) > 1 else metas[0]["filepath"],
            "metas": metas,
        })
    return sorted(books, key=lambda b: (b["author"].lower(), b["title"].lower()))


def chapter_gaps(book):
    """Missing chapter numbers inferred from track tags / filenames."""
    numbers = []
    for path in book.get("files", []):
        meta = next((m for m in book.get("metas", []) if m["filepath"] == path), {})
        number = int(meta.get("track_no") or 0) or _parse_track_number(
            os.path.basename(path))
        if number:
            numbers.append(number)
    if len(numbers) < 2:
        return []
    present = set(numbers)
    return [n for n in range(min(present), max(present) + 1) if n not in present]


def parse_comic_filename(filename, parent=""):
    stem = os.path.splitext(os.path.basename(filename))[0]
    year = _parse_year(stem)
    series_match = re.search(
        r"^(.*?)\s*(?:#|no\.?\s*|issue\s*)(\d+(?:\.\d+)?)\b", stem, flags=re.I)
    volume = 0
    if not series_match:
        vol_match = re.search(r"^(.*?)\s*(?:v\.?|vol\.?|volume)\s*(\d+)\b", stem, flags=re.I)
        if vol_match:
            series = vol_match.group(1).strip(" -_")
            volume = int(vol_match.group(2))
            issue = ""
            rest = stem[vol_match.end():]
            num_match = re.search(r"#?(\d+(?:\.\d+)?)", rest)
            issue = num_match.group(1) if num_match else ""
        else:
            series, issue = stem.strip(" -_"), ""
    else:
        series, issue = series_match.group(1).strip(" -_"), series_match.group(2)
    series = re.sub(r"\s+", " ", re.sub(r"[._]+", " ", series)).strip(" -_()")
    series = re.sub(r"\b(19|20)\d{2}\b.*$", "", series).strip(" -_()")
    if not series:
        series = parent
    return {"series": series, "number": issue, "volume": volume, "year": year}


def parse_comicinfo_xml(xml_bytes):
    info = {}
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return info
    for node in root:
        info[node.tag] = (node.text or "").strip()
    return info


def read_comic_metadata(path):
    ext = os.path.splitext(path)[1].lower()
    meta = {
        "filepath": path, "series": "", "number": "", "volume": 0,
        "issue_title": "", "writer": "", "penciller": "", "publisher": "",
        "year": 0, "genre": "", "isbn": "", "language": "", "page_count": 0,
        "format": ext.lstrip(".").upper(),
    }
    parent = os.path.basename(os.path.dirname(os.path.abspath(path)))
    parsed = parse_comic_filename(path, parent)
    meta.update({
        "series": parsed["series"], "number": parsed["number"],
        "volume": parsed["volume"], "year": parsed["year"],
    })

    if ext in (".cbz", ".epub"):
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                if ext == ".cbz":
                    meta["page_count"] = sum(
                        1 for n in names
                        if n.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif")))
                    comicinfo = next((n for n in names if n.lower().endswith("comicinfo.xml")), "")
                    if comicinfo:
                        info = parse_comicinfo_xml(archive.read(comicinfo))
                        meta["series"] = info.get("Series") or meta["series"]
                        meta["number"] = info.get("Number") or meta["number"]
                        try:
                            meta["volume"] = int(info.get("Volume") or meta["volume"] or 0)
                        except ValueError:
                            pass
                        meta["issue_title"] = info.get("Title", "")
                        meta["writer"] = info.get("Writer", "")
                        meta["penciller"] = info.get("Penciller", "")
                        meta["publisher"] = info.get("Publisher", "")
                        meta["genre"] = info.get("Genre", "")
                        meta["language"] = info.get("LanguageISO", "")
                        meta["isbn"] = re.sub(r"[^0-9Xx]", "", info.get("GTIN", ""))
                        meta["year"] = _parse_year(
                            info.get("Year", "") + info.get("Month", "")) or meta["year"]
                        if info.get("PageCount", "").isdigit():
                            meta["page_count"] = int(info["PageCount"])
                else:  # epub: minimal OPF read
                    container_name = next(
                        (n for n in names if n.lower().endswith("container.xml")), "")
                    opf_name = ""
                    if container_name:
                        try:
                            root = ET.fromstring(archive.read(container_name))
                            for node in root.iter():
                                if node.tag.lower().endswith("rootfile"):
                                    opf_name = node.get("full-path", "")
                                    break
                        except Exception:
                            opf_name = ""
                    if not opf_name:
                        opf_name = next((n for n in names if n.lower().endswith(".opf")), "")
                    if opf_name:
                        try:
                            root = ET.fromstring(archive.read(opf_name))
                            ns = {"dc": "http://purl.org/dc/elements/1.1/"}
                            title = root.findtext(".//dc:title", namespaces=ns)
                            creator = root.findtext(".//dc:creator", namespaces=ns)
                            publisher = root.findtext(".//dc:publisher", namespaces=ns)
                            date = root.findtext(".//dc:date", namespaces=ns)
                            meta["issue_title"] = (title or "").strip()
                            meta["writer"] = (creator or "").strip()
                            meta["publisher"] = (publisher or "").strip()
                            meta["year"] = _parse_year(date or "")
                            for ident in root.findall(".//dc:identifier", namespaces=ns):
                                text = re.sub(r"[^0-9Xx]", "", ident.text or "")
                                if len(text) in (10, 13):
                                    meta["isbn"] = text
                                    break
                        except Exception:
                            pass
                    meta["page_count"] = len([n for n in names if n.lower().endswith((".xhtml", ".html"))])
        except (OSError, zipfile.BadZipFile):
            pass
    elif ext == ".pdf":
        try:
            from pypdf import PdfReader  # optional dependency
            reader = PdfReader(path)
            meta["page_count"] = len(reader.pages)
            info = reader.metadata or {}
            meta["issue_title"] = str(info.get("/Title") or "")
            meta["writer"] = str(info.get("/Author") or "")
        except Exception:
            pass

    if not meta["series"]:
        meta["series"] = parent
    try:
        meta["file_size"] = os.path.getsize(path)
    except OSError:
        meta["file_size"] = 0
    return meta


