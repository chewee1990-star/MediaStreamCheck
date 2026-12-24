"""Unit tests for streamcheck_tools. Run: py -3.11 -m unittest discover tests"""
import hashlib
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "source"))

import streamcheck_tools as tools  # noqa: E402


class ToolsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, data=b"x" * 100, age_days=0):
        path = os.path.join(self.base, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        if age_days:
            old = datetime.now().timestamp() - age_days * 86400
            os.utime(path, (old, old))
        return path

    def entry(self, path):
        st = os.stat(path)
        return {"path": path, "size": st.st_size, "mtime": st.st_mtime}

    # -- titles and hashes ---------------------------------------------------

    def test_norm_title(self):
        self.assertEqual(tools.norm_title("The Amélie!!"), "amelie")
        self.assertEqual(tools.norm_title("  Alien:  Resurrection "), "alien resurrection")
        self.assertEqual(tools.norm_title(""), "")
        self.assertEqual(tools.norm_title(None), "")

    def test_file_and_partial_sha256(self):
        data = b"hello streamcheck" * 10
        path = self.write("a.bin", data)
        self.assertEqual(tools.file_sha256(path), hashlib.sha256(data).hexdigest())
        self.assertEqual(tools.partial_sha256(path, len(data)), tools.file_sha256(path))
        with self.assertRaises(OSError):
            tools.file_sha256(os.path.join(self.base, "missing.bin"))

    def test_partial_sha_ignores_middle_but_not_tail(self):
        size = 2 * 1024 * 1024 + 100
        blob = bytearray(b"a" * size)
        first = self.write("big1.bin", bytes(blob))
        blob[size // 2] = 98
        middle = self.write("big2.bin", bytes(blob))
        blob[size // 2] = 97
        blob[-1] = 98
        tail = self.write("big3.bin", bytes(blob))
        self.assertEqual(tools.partial_sha256(first, size),
                         tools.partial_sha256(middle, size))
        self.assertNotEqual(tools.partial_sha256(first, size),
                            tools.partial_sha256(tail, size))

    # -- identical groups ----------------------------------------------------

    def test_identical_groups_and_cache(self):
        a = self.write("a.mp3", b"same" * 500)
        b = self.write("sub/b.mp3", b"same" * 500)
        c = self.write("c.mp3", b"other" * 500)
        empty = self.write("empty.mp3", b"")
        d = self.write("d.mp3", b"MORE" * 700)
        e = self.write("e.mp3", b"MORE" * 700)
        entries = [self.entry(p) for p in (a, b, c, empty, d, e)]
        cache = {}
        groups = tools.identical_groups(entries, cache)
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]["reclaimable"], 2800)
        self.assertEqual(groups[0]["paths"], sorted([d, e]))
        self.assertEqual(groups[1]["paths"], sorted([a, b]))
        self.assertTrue(all("sha" in cache[p] for p in (a, b, d, e)))
        again = tools.identical_groups(entries, cache)
        self.assertEqual(again, groups)

    def test_identical_groups_no_duplicates(self):
        a = self.write("a.mp3", b"one" * 100)
        b = self.write("b.mp3", b"two" * 100)
        self.assertEqual(tools.identical_groups([self.entry(a), self.entry(b)]), [])

    # -- leftovers -----------------------------------------------------------

    def test_scan_leftovers(self):
        root = os.path.join(self.base, "lib")
        os.makedirs(root)
        recent = self.write("lib/new.mkv.part", b"x", age_days=0)
        old = self.write("lib/old.mkv.part", b"x", age_days=3)
        video = self.write("lib/Film.mkv", b"x")
        sub_ok = self.write("lib/Film.en.srt", b"x")
        sub_orphan = self.write("lib/Ghost.srt", b"x")
        junk = self.write("lib/Thumbs.db", b"x")
        self.write("lib/$RECYCLE.BIN/junk.part", b"x", age_days=9)
        os.makedirs(os.path.join(root, "empty", "nested"))
        by_path = {os.path.normpath(i["path"]): i for i in tools.scan_leftovers([root])}
        old, sub_orphan, junk = (os.path.normpath(p) for p in (old, sub_orphan, junk))
        recent, video, sub_ok = (os.path.normpath(p) for p in (recent, video, sub_ok))
        self.assertNotIn(recent, by_path)
        self.assertEqual(by_path[old]["reason"], "Partial download")
        self.assertNotIn(video, by_path)
        self.assertNotIn(sub_ok, by_path)
        self.assertEqual(by_path[sub_orphan]["reason"], "Subtitle with no matching video")
        self.assertEqual(by_path[junk]["reason"], "System junk file")
        empty_dir = os.path.join(root, "empty")
        self.assertEqual(by_path[empty_dir]["reason"], "Empty folder")
        self.assertEqual(by_path[os.path.join(empty_dir, "nested")]["reason"],
                         "Empty folder")
        self.assertNotIn(root, by_path)

    # -- renames -------------------------------------------------------------

    def test_plan_renames_film_and_sidecars(self):
        root = os.path.join(self.base, "films")
        src = self.write("films/alien.1979.mkv", b"x")
        side = self.write("films/alien.1979.en.srt", b"x")
        self.write("films/alien.1979.nfo", b"x")
        self.write("films/other.srt", b"x")
        rows = [{"filepath": src, "matched": "Alien", "title": "Alien",
                 "year": 1979, "type": "Movie"}]
        plan = tools.plan_renames(rows, [root])
        self.assertEqual(plan["conflicts"], [])
        self.assertEqual(len(plan["moves"]), 1)
        move = plan["moves"][0]
        expect = os.path.join(root, "Alien (1979)", "Alien (1979).mkv")
        self.assertEqual(move["dst"], expect)
        dests = {os.path.normpath(s["src"]): s["dst"] for s in move["sidecars"]}
        self.assertEqual(dests[os.path.normpath(side)],
                         os.path.join(root, "Alien (1979)",
                                                   "Alien (1979).en.srt"))
        self.assertEqual(len(move["sidecars"]), 2)
        self.assertTrue(os.path.exists(src))

    def test_plan_renames_tv_multi_episode(self):
        root = os.path.join(self.base, "tv")
        src = self.write("tv/ep.mkv", b"x")
        rows = [{"filepath": src, "matched": "The Show (2020)", "title": "The Show",
                 "year": 2020, "type": "TV", "season": 2, "episodes": [3, 4]}]
        plan = tools.plan_renames(rows, [root])
        dst = plan["moves"][0]["dst"]
        self.assertEqual(dst, os.path.join(root, "The Show (2020)", "Season 02",
                                           "The Show - S02E03-E04.mkv"))

    def test_plan_renames_skips_and_conflicts(self):
        root = os.path.join(self.base, "films2")
        outside = self.write("elsewhere/x.mkv", b"x")
        untitled = self.write("films2/x.mkv", b"x")
        named = self.write("films2/Alien (1979)/Alien (1979).mkv", b"x")
        existing_src = self.write("films2/dup.mkv", b"x")
        self.write("films2/Alien (1979)/Alien (1979).mkv", b"y")
        second = self.write("films2/dup2.mkv", b"x")
        rows = [
            {"filepath": outside, "matched": "X", "year": 2000, "type": "Movie"},
            {"filepath": untitled, "matched": "", "title": "", "type": "Movie"},
            {"filepath": named, "matched": "Alien", "year": 1979, "type": "Movie"},
            {"filepath": existing_src, "matched": "Alien", "year": 1979, "type": "Movie"},
            {"filepath": second, "matched": "Alien", "year": 1979, "type": "Movie"},
            {"filepath": self.write("films2/show.mkv", b"x"), "matched": "Show",
             "type": "TV", "season": None, "episodes": []},
        ]
        plan = tools.plan_renames(rows, [root])
        reasons = {(s["src"], s["reason"]) for s in plan["skipped"]}
        self.assertIn((outside, "Outside library folders"), reasons)
        self.assertIn((untitled, "No title"), reasons)
        self.assertIn((named, "Already named"), reasons)
        self.assertTrue(any(s["reason"] == "Missing season or episode"
                            for s in plan["skipped"]))
        conflicts = [c["reason"] for c in plan["conflicts"]]
        self.assertIn("Target already exists", conflicts)

    def test_apply_and_undo_renames_roundtrip(self):
        root = os.path.join(self.base, "rt")
        src = self.write("rt/movie.mkv", b"data")
        side = self.write("rt/movie.en.srt", b"subs")
        rows = [{"filepath": src, "matched": "Movie", "title": "Movie",
                 "year": 2001, "type": "Movie"}]
        plan = tools.plan_renames(rows, [root])
        result = tools.apply_renames(plan["moves"])
        self.assertEqual(len(result["done"]), 1)
        self.assertEqual(result["failed"], [])
        dst = plan["moves"][0]["dst"]
        self.assertTrue(os.path.exists(dst))
        self.assertFalse(os.path.exists(src))
        undo = tools.undo_renames(result["done"], roots=[root])
        self.assertEqual(undo["restored"], 1)
        self.assertTrue(os.path.exists(src))
        self.assertTrue(os.path.exists(side))
        self.assertFalse(os.path.exists(os.path.join(root, "Movie (2001)")))

    def test_apply_renames_failures(self):
        src = self.write("m.mkv", b"x")
        taken = self.write("taken.mkv", b"x")
        result = tools.apply_renames([
            {"src": src, "dst": taken, "sidecars": []},
            {"src": os.path.join(self.base, "gone.mkv"), "dst": taken + "2",
             "sidecars": []},
        ])
        self.assertEqual(result["done"], [])
        self.assertEqual(len(result["failed"]), 2)
        self.assertTrue(os.path.exists(src))

    def test_undo_renames_occupied_original(self):
        root = os.path.join(self.base, "occ")
        src = self.write("occ/m.mkv", b"x")
        rows = [{"filepath": src, "matched": "M", "title": "M", "year": 2000,
                 "type": "Movie"}]
        plan = tools.plan_renames(rows, [root])
        done = tools.apply_renames(plan["moves"])["done"]
        self.write("occ/m.mkv", b"new")
        undo = tools.undo_renames(done, roots=[root])
        self.assertEqual(undo["restored"], 0)
        self.assertEqual(undo["failed"][0]["error"], "Original path is occupied")

    # -- archive and hardlinks ----------------------------------------------

    def test_archive_copy_verified_removes_source(self):
        src = self.write("src.mkv", b"payload")
        dst = os.path.join(self.base, "archive", "src.mkv")
        result = tools.archive_copy(src, dst)
        self.assertTrue(result["ok"], result)
        self.assertFalse(os.path.exists(src))
        with open(dst, "rb") as fh:
            self.assertEqual(fh.read(), b"payload")

    def test_archive_copy_keeps_source_when_asked_and_refuses_existing(self):
        src = self.write("src.mkv", b"payload")
        dst = self.write("dst.mkv", b"existing")
        refused = tools.archive_copy(src, dst)
        self.assertFalse(refused["ok"])
        self.assertTrue(os.path.exists(src))
        kept = tools.archive_copy(src, os.path.join(self.base, "copy.mkv"),
                                  remove_source=False)
        self.assertTrue(kept["ok"])
        self.assertTrue(os.path.exists(src))

    def test_archive_copy_failure_keeps_source_and_drops_copy(self):
        src = self.write("src.mkv", b"payload")
        dst = os.path.join(self.base, "copy.mkv")
        real = tools.file_sha256
        calls = {"n": 0}

        def fake(path):
            calls["n"] += 1
            return real(path) if calls["n"] == 1 else "0" * 64

        tools.file_sha256 = fake
        try:
            result = tools.archive_copy(src, dst)
        finally:
            tools.file_sha256 = real
        self.assertFalse(result["ok"])
        self.assertTrue(os.path.exists(src))
        self.assertFalse(os.path.exists(dst))

    def test_archive_restore_roundtrip(self):
        src = self.write("a.mkv", b"data")
        archived = os.path.join(self.base, "vault", "a.mkv")
        self.assertTrue(tools.archive_copy(src, archived)["ok"])
        result = tools.archive_restore(archived, src)
        self.assertTrue(result["ok"], result)
        self.assertTrue(os.path.exists(src))
        self.assertFalse(os.path.exists(archived))

    def test_hardlink_and_unhardlink(self):
        keep = self.write("keep.mp3", b"song" * 100)
        dup = self.write("dup.mp3", b"song" * 100)
        try:
            os.link(keep, os.path.join(self.base, "probe-link"))
        except OSError as exc:
            self.skipTest(f"hardlinks unavailable: {exc}")
        result = tools.hardlink_duplicate(keep, dup)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["bytes_saved"], os.path.getsize(keep))
        self.assertTrue(os.path.samefile(keep, dup))
        unlinked = tools.unhardlink(dup, keep)
        self.assertTrue(unlinked["ok"], unlinked)
        self.assertFalse(os.path.samefile(keep, dup))
        with open(dup, "rb") as fh:
            self.assertEqual(fh.read(), b"song" * 100)

    def test_hardlink_refuses_different_content(self):
        keep = self.write("keep.mp3", b"one" * 100)
        dup = self.write("dup.mp3", b"two" * 100)
        result = tools.hardlink_duplicate(keep, dup)
        self.assertFalse(result["ok"])
        with open(dup, "rb") as fh:
            self.assertEqual(fh.read(), b"two" * 100)

    # -- quarantine ----------------------------------------------------------

    def test_quarantine_status_and_purge(self):
        qroot = os.path.join(self.base, "quarantine")
        old_stamp = (datetime.now() - timedelta(days=40)).strftime("%Y%m%d%H%M%S")
        new_stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        for stamp in (old_stamp, new_stamp):
            path = os.path.join(qroot, stamp, "f.bin")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"0123456789")
        os.makedirs(os.path.join(qroot, "not-a-stamp"), exist_ok=True)
        status = tools.quarantine_status(qroot, 30)
        self.assertEqual(status["count"], 2)
        self.assertEqual(status["bytes"], 20)
        self.assertTrue(status["oldest"].startswith(old_stamp[:4]))
        self.assertEqual(status["retention_days"], 30)
        preview = tools.purge_quarantine(qroot, 30, dry_run=True)
        self.assertEqual(preview["count"], 1)
        self.assertTrue(os.path.isdir(os.path.join(qroot, old_stamp)))
        done = tools.purge_quarantine(qroot, 30, dry_run=False)
        self.assertEqual(done["purged"], 1)
        self.assertFalse(os.path.isdir(os.path.join(qroot, old_stamp)))
        self.assertTrue(os.path.isdir(os.path.join(qroot, new_stamp)))
        missing = tools.quarantine_status(os.path.join(self.base, "nope"), 30)
        self.assertEqual(missing["count"], 0)

    # -- history parsers -----------------------------------------------------

    def test_parse_letterboxd_csv(self):
        text = ("\ufeffDate,Name,Year,Letterboxd URI\n"
                "2024-01-02,Alien,1979,https://boxd.it/x\n"
                "2024-02-03,,1986,\n"
                "2024-03-04,Aliens,,https://boxd.it/y\n")
        entries = tools.parse_letterboxd_csv(text)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0], {"kind": "film", "title": "Alien", "year": 1979,
                                      "watched_at": "2024-01-02"})
        self.assertEqual(entries[1]["year"], "")
        self.assertEqual(tools.parse_letterboxd_csv("a,b,c\n1,2,3\n"), [])

    def test_parse_trakt_history(self):
        payload = {"history": [
            {"type": "movie", "watched_at": "2024-01-01T00:00:00Z",
             "movie": {"title": "Alien", "year": 1979}},
            {"type": "episode", "watched_at": "2024-01-02T00:00:00Z",
             "show": {"title": "Show", "year": 2020}},
            {"type": "season", "season": {"title": "Nope"}},
            {"type": "movie", "movie": {"title": ""}},
        ]}
        entries = tools.parse_trakt_history(payload)
        self.assertEqual([e["kind"] for e in entries], ["film", "episode"])
        self.assertEqual(entries[1]["title"], "Show")
        listed = tools.parse_trakt_history([payload["history"][0]])
        self.assertEqual(listed[0]["title"], "Alien")
        self.assertEqual(tools.parse_trakt_history(None), [])

    def test_parse_lastfm_recent(self):
        payload = {"recenttracks": {"track": [
            {"name": "Song", "artist": {"#text": "Band"}, "date": {"uts": "1700000000"}},
            {"name": "Live", "artist": {"#text": "Band"}, "@attr": {"nowplaying": "true"}},
            {"name": "NoDate", "artist": {"#text": "Band"}},
        ], "@attr": {"totalPages": "1"}}}
        entries = tools.parse_lastfm_recent(payload)
        self.assertEqual([e["title"] for e in entries], ["Song", "NoDate"])
        self.assertEqual(entries[0]["watched_at"], "2023-11-14T22:13:20Z")
        self.assertEqual(entries[1]["watched_at"], "")
        single = {"recenttracks": {"track": payload["recenttracks"]["track"][0]}}
        self.assertEqual(len(tools.parse_lastfm_recent(single)), 1)
        self.assertEqual(tools.parse_lastfm_recent({}), [])

    def test_aggregate_and_apply_history(self):
        entries = [
            {"kind": "film", "title": "Alien", "watched_at": "2024-01-01"},
            {"kind": "film", "title": "The Alien", "watched_at": "2025-06-01"},
            {"kind": "track", "artist": "Band", "title": "Song",
             "watched_at": "2024-03-01"},
            {"kind": "episode", "title": "Show", "watched_at": "2024-04-01"},
        ]
        agg = tools.aggregate_history(entries)
        self.assertEqual(agg["alien"], {"count": 2, "last": "2025-06-01"})
        rows = [
            {"matched": "Alien (1979)", "title": "Alien", "play_count": 5},
            {"matched": "Unseen", "title": "Unseen"},
        ]
        matched = tools.apply_history(rows, "video", agg)
        self.assertEqual(matched, 1)
        self.assertEqual(rows[0]["play_count"], 5)
        self.assertEqual(rows[0]["last_watched"], "2025-06-01")
        self.assertTrue(rows[0]["watched"])
        music = [{"artist": "Band", "title": "Song", "play_count": 0}]
        self.assertEqual(tools.apply_history(music, "music", agg), 1)
        self.assertEqual(music[0]["play_count"], 1)
        self.assertEqual(tools.apply_history(music, "comic", agg), 0)

    # -- gaps and disk usage -------------------------------------------------

    def test_discography_gaps(self):
        result = tools.discography_gaps(
            ["Abbey Road", "Let It Be"],
            ["Abbey Road (Remastered)", "Let It Be [Deluxe]", "Revolver",
             "Revolver (2012)"])
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["missing"], ["Revolver"])
        self.assertEqual(result["owned"], ["Abbey Road", "Let It Be"])

    def test_comic_issue_gaps(self):
        rows = ([{"series": "Saga", "number": n, "volume": 1}
                 for n in ("1", "2", "2.0", "5", "1.5", "Annual", "")]
                + [{"series": "Saga", "number": 1, "volume": 2}]
                + [{"series": "Solo", "number": 3, "volume": 1}])
        gaps = tools.comic_issue_gaps(rows)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["series"], "Saga")
        self.assertEqual(gaps[0]["missing"], [3, 4])
        self.assertEqual(gaps[0]["owned"], 3)

    def test_franchise_gaps(self):
        rows = [{"tmdb_id": 1}, {"tmdb_id": 2}]
        collections = {
            10: {"name": "Alien Saga", "parts": [
                {"tmdb_id": 1, "title": "Alien", "release_date": "1979-05-25"},
                {"tmdb_id": 3, "title": "Aliens", "release_date": "1986-07-18"},
                {"tmdb_id": 4, "title": "Future", "release_date": "2999-01-01"},
                {"tmdb_id": 5, "title": "Undated", "release_date": ""},
            ]},
            11: {"name": "Other", "parts": [
                {"tmdb_id": 9, "title": "Nope", "release_date": "2000-01-01"}]},
            12: {"name": "Complete", "parts": [
                {"tmdb_id": 2, "title": "Owned", "release_date": "2001-01-01"}]},
        }
        gaps = tools.franchise_gaps(rows, collections, today=date(2026, 1, 1))
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["name"], "Alien Saga")
        self.assertEqual(gaps[0]["owned"], 1)
        self.assertEqual(gaps[0]["total"], 2)
        self.assertEqual(gaps[0]["missing"],
                         [{"tmdb_id": 3, "title": "Aliens", "year": 1986}])

    def test_disk_usage(self):
        root = os.path.join(self.base, "lib")
        rows = [
            {"filepath": os.path.join(root, "A", "one.mp3"), "file_size": 100},
            {"filepath": os.path.join(root, "A", "B", "two.mp3"), "file_size": 50},
            {"filepath": os.path.join(root, "top.mp3"), "file_size": 10},
            {"filepath": r"C:\elsewhere\x.mp3", "file_size": 5},
            {"filepath": "", "file_size": 999},
        ]
        usage = tools.disk_usage(rows, [root], depth=1)
        self.assertEqual(usage["total_bytes"], 165)
        by_folder = {f["folder"]: f for f in usage["folders"]}
        self.assertEqual(by_folder[os.path.join(root, "A")]["bytes"], 150)
        self.assertEqual(by_folder[root]["bytes"], 10)
        self.assertEqual(by_folder["(other)"]["bytes"], 5)
        limited = tools.disk_usage(rows, [root], depth=1, limit=1)
        self.assertEqual(limited["folders"][-1]["folder"], "(other folders)")
        self.assertEqual(limited["folders"][-1]["bytes"], 15)
        deep = tools.disk_usage(rows, [root], depth=2)
        self.assertIn(os.path.join(root, "A", "B"),
                      {f["folder"] for f in deep["folders"]})


if __name__ == "__main__":
    unittest.main()
