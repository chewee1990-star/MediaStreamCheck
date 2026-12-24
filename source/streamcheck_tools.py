"""Pure helpers for StreamCheck: hashing, leftovers, renames, archives, history and gap reports.

Standard library only. Nothing here starts a server or makes network calls. Destructive
helpers verify a copy before the original is removed, and a failure leaves originals alone.
"""

import csv
import hashlib
import io
import os
import re
import shutil
import stat
import unicodedata
from datetime import date, datetime, timedelta, timezone


VIDEO_EXTS = {
    ".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".ts", ".m2ts",
    ".mpg", ".mpeg", ".webm", ".flv",
}
AUDIO_EXTS = {
    ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".wav", ".wma",
    ".alac", ".ape",
}
SUBTITLE_EXTS = {".srt", ".sub", ".idx", ".ass", ".ssa", ".vtt"}
SIDECAR_EXTS = SUBTITLE_EXTS | {".nfo"}
PARTIAL_SUFFIXES = (".part", ".crdownload", ".!qb", ".partial", ".download")
JUNK_NAMES = {"thumbs.db", ".ds_store"}

MIB = 1024 * 1024
MISSING_CAP = 200
TV_TYPES = {"tv", "tv show", "show", "series", "episode"}

_STAMP = re.compile(r"[0-9]{14}")
_WHOLE = re.compile(r"[0-9]+(?:\.0*)?")
_TRAILING_YEAR = re.compile(r"^(.*\S)\s*\(((?:19|20)\d{2})\)$")
_BRACKETED = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def norm_title(text):
    """Comparison key for titles: accents and case dropped, leading 'the ' removed, punctuation as spaces."""
    folded = unicodedata.normalize("NFKD", str(text or ""))
    plain = "".join(ch for ch in folded if not unicodedata.combining(ch)).lower().strip()
    if plain.startswith("the "):
        plain = plain[4:]
    return re.sub(r"[\W_]+", " ", plain).strip()


def _whole_number(value):
    """Non-negative int for whole-number input (int, float or digit text), otherwise None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value >= 0 else None
    if isinstance(value, int):
        return value if value >= 0 else None
    text = str(value or "").strip()
    if _WHOLE.fullmatch(text):
        return int(text.split(".")[0])
    return None


def _split_year(text):
    """Split a trailing ' (YYYY)' off a display title, returning (title, year or '')."""
    text = text.strip()
    match = _TRAILING_YEAR.match(text)
    return (match.group(1), match.group(2)) if match else (text, "")


def _clean_name(text):
    """Make text usable as one Windows file or folder name component."""
    cleaned = _BAD_NAME_CHARS.sub("", str(text or ""))
    return " ".join(cleaned.split()).rstrip(" .")


def _path_key(path):
    return os.path.normcase(os.path.abspath(str(path))).lower()


def _longest_root(path, roots):
    """The root (as given) that holds path, preferring the longest; None if no root does."""
    key = _path_key(path)
    best, best_key = None, ""
    for root in roots or ():
        if not root:
            continue
        root_key = _path_key(root)
        if key.startswith(root_key.rstrip(os.sep) + os.sep) and len(root_key) > len(best_key):
            best, best_key = root, root_key
    return best


def _is_link(path):
    """True for symlinks and Windows junctions, which os.walk would otherwise enter."""
    if os.path.islink(path):
        return True
    try:
        return bool(os.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except (OSError, AttributeError):
        return False


def _remove_quietly(path):
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _year_value(value):
    number = _whole_number(value)
    return number if number else ""


def _track_key(artist, title):
    title_key = norm_title(title)
    return f"{norm_title(artist)}|{title_key}" if title_key else ""


def _video_key(row):
    show, _year = _split_year(str(row.get("matched") or row.get("title") or ""))
    return norm_title(show)


def file_sha256(path):
    """Full SHA-256 hex digest, read in 1 MiB chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(MIB), b""):
            digest.update(chunk)
    return digest.hexdigest()


def partial_sha256(path, size):
    """Cheap pre-filter digest: the size plus the first and last 1 MiB (whole file up to 2 MiB)."""
    if size <= 2 * MIB:
        return file_sha256(path)
    digest = hashlib.sha256(str(size).encode("ascii"))
    with open(path, "rb") as fh:
        digest.update(fh.read(MIB))
        fh.seek(size - MIB)
        digest.update(fh.read(MIB))
    return digest.hexdigest()


def _cached_digest(cache, entry, field):
    path, size, mtime = entry["path"], entry["size"], entry["mtime"]
    slot = cache.get(path)
    if not (isinstance(slot, dict) and slot.get("size") == size and slot.get("mtime") == mtime):
        slot = {"size": size, "mtime": mtime}
    if field not in slot:
        slot[field] = partial_sha256(path, size) if field == "partial" else file_sha256(path)
    cache[path] = slot
    return slot[field]


def _group_by_digest(members, field, cache):
    buckets = {}
    for entry in members:
        try:
            digest = _cached_digest(cache, entry, field)
        except OSError:
            continue
        buckets.setdefault(digest, []).append(entry)
    return buckets


def identical_groups(entries, cache=None):
    """Groups of byte-identical files, most reclaimable space first.

    Narrows by size, then by partial digest, then by full digest. cache maps path to
    {"size", "mtime", "partial", "sha"} and is updated in place; a stored digest is only
    reused while the file's size and mtime still match.
    """
    cache = {} if cache is None else cache
    by_size, seen = {}, set()
    for entry in entries:
        path = str(entry["path"])
        size = int(entry.get("size") or 0)
        key = _path_key(path)
        if size <= 0 or key in seen:
            continue
        seen.add(key)
        by_size.setdefault(size, []).append(
            {"path": path, "size": size, "mtime": float(entry.get("mtime") or 0)})
    groups = []
    for size, bucket in by_size.items():
        if len(bucket) < 2:
            continue
        for partial_members in _group_by_digest(bucket, "partial", cache).values():
            if len(partial_members) < 2:
                continue
            for sha, members in _group_by_digest(partial_members, "sha", cache).items():
                if len(members) > 1:
                    paths = sorted(member["path"] for member in members)
                    groups.append({
                        "size": size, "sha": sha, "paths": paths,
                        "reclaimable": size * (len(paths) - 1),
                    })
    groups.sort(key=lambda group: (-group["reclaimable"], group["paths"][0]))
    return groups


def _skipped_dir(name):
    return name.startswith("$") or name.lower() == "system volume information"


def _file_reason(dirpath, name, video_stems, cutoff):
    lower = name.lower()
    if lower.endswith(PARTIAL_SUFFIXES):
        try:
            modified = datetime.fromtimestamp(os.path.getmtime(os.path.join(dirpath, name)))
        except OSError:
            return ""
        return "Partial download" if modified < cutoff else ""
    stem, ext = os.path.splitext(lower)
    if ext in SUBTITLE_EXTS:
        if any(stem == video or stem.startswith(video + ".") for video in video_stems):
            return ""
        return "Subtitle with no matching video"
    return "System junk file" if lower in JUNK_NAMES else ""


def _leftovers_under(root, cutoff):
    folders = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        # Emptiness counts every child folder, so skipped or linked children keep a parent non-empty.
        folders.append((dirpath, list(dirnames), filenames))
        dirnames[:] = [name for name in dirnames
                       if not _skipped_dir(name) and not _is_link(os.path.join(dirpath, name))]
    empty = set()
    for dirpath, children, filenames in reversed(folders):
        if not filenames and all(os.path.join(dirpath, name) in empty for name in children):
            empty.add(dirpath)
    found = []
    for dirpath, _children, filenames in folders:
        if dirpath in empty and dirpath != root:
            found.append({"path": dirpath, "kind": "folder", "bytes": 0,
                          "reason": "Empty folder", "folder": os.path.dirname(dirpath)})
        video_stems = {os.path.splitext(name)[0].lower() for name in filenames
                       if os.path.splitext(name)[1].lower() in VIDEO_EXTS}
        for name in filenames:
            reason = _file_reason(dirpath, name, video_stems, cutoff)
            if not reason:
                continue
            path = os.path.join(dirpath, name)
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            found.append({"path": path, "kind": "file", "bytes": size,
                          "reason": reason, "folder": dirpath})
    return found


def scan_leftovers(roots, min_age_hours=24, now=None):
    """Partial downloads, orphan subtitles, system junk and empty folders under roots."""
    now = datetime.now() if now is None else now
    cutoff = now - timedelta(hours=min_age_hours)
    found, seen = [], set()
    for root in roots:
        for item in _leftovers_under(root, cutoff):
            key = _path_key(item["path"])
            if key not in seen:
                seen.add(key)
                found.append(item)
    return found


def _starts_with_stem(name, stem):
    return name[:len(stem)].lower() == stem.lower() and name[len(stem):len(stem) + 1] == "."


def _sidecars_of(src):
    """(path, remainder) for each sidecar that belongs to the video at src."""
    folder, name = os.path.split(src)
    stem = os.path.splitext(name)[0]
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    videos = [os.path.splitext(other)[0] for other in names
              if os.path.splitext(other)[1].lower() in VIDEO_EXTS]
    videos.append(stem)
    found = []
    for other in names:
        if os.path.splitext(other)[1].lower() not in SIDECAR_EXTS:
            continue
        if not _starts_with_stem(other, stem):
            continue
        # A sidecar belongs to the longest video stem it starts with, so
        # 'Film.Extended.en.srt' goes with 'Film.Extended.mkv', not 'Film.mkv'.
        owner = max((video for video in videos if _starts_with_stem(other, video)), key=len)
        if owner.lower() == stem.lower():
            found.append((os.path.join(folder, other), other[len(stem):]))
    return found


def plan_renames(rows, roots, now=None):
    """Plan renames into 'Title (Year)' folders, with TV under 'Season NN'. Nothing is moved.

    Returns moves, conflicts and skipped rows. now is accepted for API symmetry and not used.
    """
    plan = {"moves": [], "conflicts": [], "skipped": []}
    planned = set()
    for row in rows:
        src = row.get("filepath")
        if not src:
            continue
        root = _longest_root(src, roots)
        if root is None:
            plan["skipped"].append({"src": src, "reason": "Outside library folders"})
            continue
        title, title_year = _split_year(str(row.get("matched") or row.get("title") or ""))
        title = _clean_name(title)
        if not title:
            plan["skipped"].append({"src": src, "reason": "No title"})
            continue
        year = str(_whole_number(row.get("year")) or title_year or "")
        show = f"{title} ({year})" if year else title
        kind = str(row.get("type") or "").strip().lower()
        season = _whole_number(row.get("season"))
        episodes = sorted({number for number in (_whole_number(e) for e in row.get("episodes") or [])
                           if number is not None})
        if kind in TV_TYPES or (season is not None and episodes):
            if season is None or not episodes:
                plan["skipped"].append({"src": src, "reason": "Missing season or episode"})
                continue
            code = f"S{season:02d}E{episodes[0]:02d}"
            if len(episodes) > 1:
                code += f"-E{episodes[-1]:02d}"
            folder = os.path.join(root, show, f"Season {season:02d}")
            stem = f"{title} - {code}"
        else:
            folder = os.path.join(root, show)
            stem = show
        dst = os.path.join(folder, stem + os.path.splitext(src)[1])
        dst_key = _path_key(dst)
        if dst_key == _path_key(src):
            plan["skipped"].append({"src": src, "reason": "Already named"})
            continue
        if os.path.exists(dst):
            plan["conflicts"].append({"src": src, "dst": dst, "reason": "Target already exists"})
            continue
        if dst_key in planned:
            plan["conflicts"].append({"src": src, "dst": dst, "reason": "Duplicate target in plan"})
            continue
        claimed, pairs, conflict = {dst_key}, [], None
        for side_src, remainder in _sidecars_of(src):
            side_dst = os.path.join(folder, stem + remainder)
            side_key = _path_key(side_dst)
            if os.path.exists(side_dst):
                conflict = {"src": side_src, "dst": side_dst, "reason": "Target already exists"}
                break
            if side_key in planned or side_key in claimed:
                conflict = {"src": side_src, "dst": side_dst, "reason": "Duplicate target in plan"}
                break
            claimed.add(side_key)
            pairs.append({"src": side_src, "dst": side_dst})
        if conflict:
            plan["conflicts"].append(conflict)
            continue
        planned |= claimed
        plan["moves"].append({"src": src, "dst": dst, "reason": "Rename", "sidecars": pairs})
    return plan


def _move(src, dst):
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    shutil.move(src, dst)


def apply_renames(moves):
    """Carry out planned moves in order, with each video's sidecars. Failures never roll back."""
    done, failed = [], []
    for move in moves:
        src, dst = move["src"], move["dst"]
        if os.path.exists(dst):
            failed.append({"src": src, "error": "Target already exists"})
            continue
        if not os.path.exists(src):
            failed.append({"src": src, "error": "Source missing"})
            continue
        try:
            _move(src, dst)
        except OSError as exc:
            failed.append({"src": src, "error": str(exc)})
            continue
        moved = []
        for side in move.get("sidecars") or []:
            side_src, side_dst = side["src"], side["dst"]
            if not os.path.exists(side_src):
                continue
            if os.path.exists(side_dst):
                failed.append({"src": side_src, "error": "Target already exists"})
                continue
            try:
                _move(side_src, side_dst)
            except OSError as exc:
                failed.append({"src": side_src, "error": str(exc)})
                continue
            moved.append({"src": side_src, "dst": side_dst})
        done.append({"src": src, "dst": dst, "sidecars": moved})
    return {"done": done, "failed": failed}


def _prune_empty(folder, stop):
    """Remove folder and its parents while empty, never passing a stop folder."""
    while _path_key(folder) not in stop:
        try:
            if os.listdir(folder):
                return
            os.rmdir(folder)
        except OSError:
            return
        parent = os.path.dirname(folder)
        if parent == folder:
            return
        folder = parent


def _move_back(src, dst):
    """Move dst back to src; returns an error message, or '' on success."""
    if os.path.exists(src):
        return "Original path is occupied"
    if not os.path.exists(dst):
        return "Moved file missing"
    try:
        _move(dst, src)
    except OSError as exc:
        return str(exc)
    return ""


def undo_renames(done, roots=()):
    """Move applied renames back to their original paths, newest first."""
    stop = {_path_key(root) for root in roots if root}
    restored, failed = 0, []
    for item in reversed(done):
        error = _move_back(item["src"], item["dst"])
        if error:
            failed.append({"src": item["src"], "error": error})
            continue
        restored += 1
        vacated = [item["dst"]]
        for side in item.get("sidecars") or []:
            error = _move_back(side["src"], side["dst"])
            if error:
                failed.append({"src": side["src"], "error": error})
            else:
                vacated.append(side["dst"])
        for path in vacated:
            _prune_empty(os.path.dirname(os.path.abspath(path)), stop)
    return {"restored": restored, "failed": failed}


def _copy_result(error, digest="", size=0):
    return {"ok": not error, "error": error, "sha256": digest, "bytes": size}


def _verified_copy(src, dest, remove_source):
    if os.path.exists(dest):
        return _copy_result("Destination already exists")
    try:
        os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
        shutil.copy2(src, dest)
        size = os.path.getsize(src)
        digest = file_sha256(src)
        if os.path.getsize(dest) != size or file_sha256(dest) != digest:
            raise OSError("Copy does not match the original")
    except OSError as exc:
        _remove_quietly(dest)
        return _copy_result(str(exc))
    if remove_source:
        try:
            os.remove(src)
        except OSError as exc:
            return _copy_result(f"Copied and verified, but the original was kept: {exc}", digest, size)
    return _copy_result("", digest, size)


def archive_copy(src, dest, remove_source=True):
    """Copy src to dest, verify size and SHA-256, then remove src only if asked and verified."""
    return _verified_copy(src, dest, remove_source)


def archive_restore(archived, original):
    """Copy an archived file back to original, verify it, then remove the archived copy."""
    return _verified_copy(archived, original, True)


def _link_problem(keep, dup):
    for path in (keep, dup):
        if not os.path.isfile(path):
            return f"Not a file: {path}"
    keep_stat, dup_stat = os.stat(keep), os.stat(dup)
    if keep_stat.st_size != dup_stat.st_size:
        return "Sizes differ"
    if keep_stat.st_dev != dup_stat.st_dev:
        return "Files are on different volumes"
    if os.path.samefile(keep, dup):
        return "Already the same file"
    if file_sha256(keep) != file_sha256(dup):
        return "Contents differ"
    return ""


def hardlink_duplicate(keep, dup):
    """Make dup a hard link to keep, once both are checked to hold identical bytes."""
    tmp = dup + ".sc-link-tmp"
    try:
        problem = _link_problem(keep, dup)
        if not problem:
            size = os.path.getsize(dup)
            os.link(keep, tmp)
            os.replace(tmp, dup)
            return {"ok": True, "error": "", "bytes_saved": size}
    except OSError as exc:
        problem = str(exc)
    _remove_quietly(tmp)
    return {"ok": False, "error": problem, "bytes_saved": 0}


def unhardlink(dup, keep):
    """Give dup its own copy of keep, verified before it replaces dup."""
    if not os.path.isfile(dup):
        return {"ok": False, "error": f"Not a file: {dup}"}
    tmp = dup + ".sc-copy-tmp"
    try:
        shutil.copy2(keep, tmp)
        if file_sha256(tmp) != file_sha256(keep):
            raise OSError("Copy does not match the original")
        os.replace(tmp, dup)
    except OSError as exc:
        _remove_quietly(tmp)
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "error": ""}


def _stamp_folders(qroot):
    """(created, path) for each YYYYMMDDHHMMSS folder directly inside qroot, oldest first."""
    try:
        names = os.listdir(qroot)
    except OSError:
        return []
    found = []
    for name in names:
        path = os.path.join(qroot, name)
        if not _STAMP.fullmatch(name) or not os.path.isdir(path):
            continue
        try:
            found.append((datetime.strptime(name, "%Y%m%d%H%M%S"), path))
        except ValueError:
            continue
    return sorted(found)


def _tree_totals(folder):
    count = total = 0
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        dirnames[:] = [name for name in dirnames if not _is_link(os.path.join(dirpath, name))]
        for name in filenames:
            count += 1
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    return count, total


def quarantine_status(qroot, retention_days, now=None):
    """Files and bytes held in quarantine stamp folders, plus the oldest stamp."""
    stamps = _stamp_folders(qroot)
    count = total = 0
    for _created, path in stamps:
        files, size = _tree_totals(path)
        count += files
        total += size
    return {
        "count": count,
        "bytes": total,
        "oldest": stamps[0][0].isoformat() if stamps else "",
        "retention_days": retention_days,
    }


def purge_quarantine(qroot, retention_days, now=None, dry_run=True):
    """List stamp folders older than retention_days and, unless dry_run, delete them."""
    now = datetime.now() if now is None else now
    cutoff = now - timedelta(days=retention_days)
    items = []
    for created, path in _stamp_folders(qroot):
        if created < cutoff:
            _files, size = _tree_totals(path)
            items.append({"path": path, "bytes": size, "created": created.isoformat()})
    result = {"items": items, "count": len(items), "bytes": sum(item["bytes"] for item in items)}
    if dry_run:
        return result
    purged, failed = 0, []
    for item in items:
        try:
            shutil.rmtree(item["path"])
            purged += 1
        except OSError as exc:
            failed.append({"path": item["path"], "error": str(exc)})
    result.update(purged=purged, failed=failed)
    return result


def parse_letterboxd_csv(text):
    """Film entries from a Letterboxd watched.csv export; headers match case-insensitively."""
    try:
        reader = csv.DictReader(io.StringIO(str(text or "").lstrip("\ufeff")))
        columns = {str(name).strip().lower(): name for name in reader.fieldnames or []}
        if "name" not in columns:
            return []
        name_col, year_col, date_col = columns["name"], columns.get("year"), columns.get("date")
        entries = []
        for row in reader:
            title = str(row.get(name_col) or "").strip()
            if not title:
                continue
            entries.append({
                "kind": "film", "title": title,
                "year": _year_value(row.get(year_col)) if year_col else "",
                "watched_at": str(row.get(date_col) or "").strip() if date_col else "",
            })
        return entries
    except csv.Error as exc:
        raise ValueError(f"Not a readable CSV file: {exc}") from exc


def parse_trakt_history(data):
    """Movie and episode entries from a Trakt history export (a list, or {"history": [...]})."""
    items = data.get("history") if isinstance(data, dict) else data
    entries = []
    for item in (items if isinstance(items, list) else []):
        if not isinstance(item, dict):
            continue
        if item.get("type") == "movie" and isinstance(item.get("movie"), dict):
            kind, media = "film", item["movie"]
        elif item.get("type") == "episode" and isinstance(item.get("show"), dict):
            kind, media = "episode", item["show"]
        else:
            continue
        title = str(media.get("title") or "").strip()
        if title:
            entries.append({
                "kind": kind, "title": title, "year": _year_value(media.get("year")),
                "watched_at": str(item.get("watched_at") or ""),
            })
    return entries


def _uts_iso(info):
    seconds = _whole_number(info.get("uts") if isinstance(info, dict) else None)
    if seconds is None:
        return ""
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return ""


def parse_lastfm_recent(payload):
    """Scrobbles from a Last.fm user.getrecenttracks payload; now-playing entries are skipped."""
    recent = payload.get("recenttracks") if isinstance(payload, dict) else None
    tracks = recent.get("track") if isinstance(recent, dict) else None
    if isinstance(tracks, dict):
        tracks = [tracks]
    entries = []
    for item in (tracks if isinstance(tracks, list) else []):
        if not isinstance(item, dict):
            continue
        attrs = item.get("@attr")
        if isinstance(attrs, dict) and attrs.get("nowplaying") == "true":
            continue
        artist = item.get("artist")
        if isinstance(artist, dict):
            artist = artist.get("#text")
        title = str(item.get("name") or "").strip()
        if title:
            entries.append({
                "kind": "track", "artist": str(artist or "").strip(), "title": title,
                "watched_at": _uts_iso(item.get("date")),
            })
    return entries


def _history_key(entry):
    if entry.get("kind") == "track":
        return _track_key(entry.get("artist"), entry.get("title"))
    if entry.get("kind") in ("film", "episode"):
        return norm_title(entry.get("title"))
    return ""


def aggregate_history(entries):
    """Play counts and latest watch time per title (films, episodes) or artist and track."""
    totals = {}
    for entry in entries or []:
        key = _history_key(entry)
        if not key:
            continue
        slot = totals.setdefault(key, {"count": 0, "last": ""})
        slot["count"] += 1
        slot["last"] = max(slot["last"], str(entry.get("watched_at") or ""))
    return totals


def apply_history(rows, kind, history):
    """Copy counts and watched flags from history onto matching rows; returns the match count."""
    if kind not in ("video", "music"):
        return 0
    history = history or {}
    matched = 0
    for row in rows:
        key = _track_key(row.get("artist"), row.get("title")) if kind == "music" else _video_key(row)
        hit = history.get(key) if key else None
        if not hit:
            continue
        matched += 1
        count = int(hit.get("count") or 0)
        row["play_count"] = max(_whole_number(row.get("play_count")) or 0, count)
        row["last_watched"] = max(str(row.get("last_watched") or ""), str(hit.get("last") or ""))
        if count > 0:
            row["watched"] = True
    return matched


def _album_key(title):
    text = str(title or "")
    previous = None
    while previous != text:
        previous, text = text, _BRACKETED.sub(" ", text)
    return norm_title(text)


def discography_gaps(owned_albums, release_group_titles):
    """Owned albums and release groups, matched ignoring bracketed edition notes."""
    owned_albums = list(owned_albums or [])
    groups = {}
    for title in release_group_titles or []:
        key = _album_key(title)
        if key and (key not in groups or str(title) < groups[key]):
            groups[key] = str(title)
    owned_keys = {_album_key(name) for name in owned_albums}
    return {
        "owned": sorted({name for name in owned_albums if _album_key(name) in groups}),
        "missing": sorted(title for key, title in groups.items() if key not in owned_keys),
        "total": len(groups),
    }


def comic_issue_gaps(rows):
    """Missing issue numbers per series and volume, for series with at least two owned issues."""
    series_groups = {}
    for row in rows or []:
        name = str(row.get("series") or "").strip()
        series_key = norm_title(name)
        if not series_key:
            continue
        volume = _whole_number(row.get("volume")) or 0
        group = series_groups.setdefault((series_key, volume), {"series": name, "numbers": set()})
        number = _whole_number(row.get("number"))
        if number is not None:
            group["numbers"].add(number)
    found = []
    for (_series_key, volume), group in series_groups.items():
        numbers = group["numbers"]
        if len(numbers) < 2:
            continue
        low, high = min(numbers), max(numbers)
        gap_count = (high - low + 1) - len(numbers)
        if gap_count <= 0:
            continue
        missing = []
        for number in range(low, high + 1):
            if number not in numbers:
                missing.append(number)
                if len(missing) == MISSING_CAP:
                    break
        found.append((gap_count, {
            "series": group["series"], "volume": volume, "owned": len(numbers),
            "min": low, "max": high, "missing": missing,
        }))
    found.sort(key=lambda pair: -pair[0])
    return [entry for _count, entry in found]


def _parse_date(text):
    try:
        return datetime.strptime(str(text or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def franchise_gaps(rows, collections, today=None):
    """Released collection films the library lacks, for collections it already holds part of."""
    today = date.today() if today is None else today
    if isinstance(today, datetime):
        today = today.date()
    owned = {number for number in (_whole_number(row.get("tmdb_id")) for row in rows or [])
             if number is not None}
    gaps = []
    for collection_key, collection in (collections or {}).items():
        collection_id = _whole_number(collection_key)
        if collection_id is None:
            continue
        owned_count = released = 0
        missing = []
        for part in collection.get("parts") or []:
            tmdb_id = _whole_number(part.get("tmdb_id"))
            if tmdb_id is None:
                continue
            if tmdb_id in owned:
                owned_count += 1
            released_on = _parse_date(part.get("release_date"))
            if released_on is None or released_on > today:
                continue
            released += 1
            if tmdb_id not in owned:
                missing.append((released_on, tmdb_id, part.get("title") or ""))
        if owned_count and missing:
            missing.sort(key=lambda item: (item[0], item[1]))
            gaps.append({
                "collection_id": collection_id, "name": collection.get("name") or "",
                "owned": owned_count, "total": released,
                "missing": [{"tmdb_id": tmdb_id, "title": title, "year": when.year}
                            for when, tmdb_id, title in missing],
            })
    gaps.sort(key=lambda gap: -len(gap["missing"]))
    return gaps


def _folder_under(root, path, depth):
    relative = os.path.relpath(os.path.dirname(os.path.abspath(path)), os.path.abspath(root))
    parts = [part for part in relative.split(os.sep) if part not in ("", os.curdir)]
    return os.path.join(os.path.normpath(root), *parts[:max(0, int(depth))])


def disk_usage(rows, roots, depth=1, limit=80):
    """Bytes and file counts per library folder, from each row's file_size."""
    buckets, total = {}, 0
    for row in rows:
        path = row.get("filepath")
        if not path:
            continue
        size = _whole_number(row.get("file_size")) or 0
        total += size
        root = _longest_root(path, roots)
        folder = "(other)" if root is None else _folder_under(root, path, depth)
        entry = buckets.setdefault(folder, {"folder": folder, "bytes": 0, "files": 0})
        entry["bytes"] += size
        entry["files"] += 1
    folders = sorted(buckets.values(), key=lambda entry: (-entry["bytes"], entry["folder"]))
    limit = max(0, int(limit))
    if len(folders) > limit:
        rest = folders[limit:]
        folders = folders[:limit] + [{
            "folder": "(other folders)",
            "bytes": sum(entry["bytes"] for entry in rest),
            "files": sum(entry["files"] for entry in rest),
        }]
    return {"total_bytes": total, "folders": folders}
