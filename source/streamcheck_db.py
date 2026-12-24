"""SQLite storage for StreamCheck (Phase 3).

Replaces the per-kind JSON cache files and per-provider lookup JSON files:
one database with ``items`` (cache entries per library kind) and ``lookups``
(provider search cache), written incrementally per row so a scan killed
midway keeps its completed work.  Legacy JSON caches are imported on first
use.  All access is serialised through one re-entrant lock (worker threads
share a single connection in WAL mode).
"""

import json
import os
import sqlite3
import threading
import time


SCHEMA_VERSION = 3


class Storage:
    def __init__(self, db_path):
        self.db_path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS items (
                    kind TEXT NOT NULL,
                    key TEXT NOT NULL,
                    signature TEXT,
                    fingerprint TEXT,
                    payload TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (kind, key)
                );
                CREATE TABLE IF NOT EXISTS lookups (
                    name TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    stored_at REAL NOT NULL,
                    PRIMARY KEY (name, key)
                );
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
                CREATE TABLE IF NOT EXISTS decisions (
                    kind TEXT NOT NULL,
                    key TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (kind, key)
                );
                CREATE TABLE IF NOT EXISTS candidates (
                    kind TEXT NOT NULL,
                    key TEXT NOT NULL,
                    candidates TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (kind, key)
                );
                CREATE TABLE IF NOT EXISTS actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    taken_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wanted (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    year TEXT,
                    artist TEXT,
                    providers TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at REAL NOT NULL,
                    last_checked_at REAL
                );
                """
            )
            version_row = self.conn.execute("PRAGMA user_version").fetchone()
            version = version_row[0] if version_row else 0
            if version < SCHEMA_VERSION:
                self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.schema_version = SCHEMA_VERSION
            self.conn.commit()

    # -- generic meta ------------------------------------------------------
    def _meta_get(self, key):
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def _meta_set(self, key, value):
        self.conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))

    # -- items (library caches) --------------------------------------------
    def put_item(self, kind, key, payload):
        if not isinstance(payload, dict):
            return
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO items VALUES (?,?,?,?,?,?)",
                (kind, str(key), payload.get("signature"),
                 payload.get("fingerprint"), json.dumps(payload, ensure_ascii=False),
                 time.time()),
            )
            self.conn.commit()

    def get_item(self, kind, key):
        with self.lock:
            row = self.conn.execute(
                "SELECT payload FROM items WHERE kind=? AND key=?",
                (kind, str(key))).fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None

    def load_items(self, kind):
        with self.lock:
            rows = self.conn.execute(
                "SELECT key, payload FROM items WHERE kind=?", (kind,)).fetchall()
        out = {}
        for key, payload in rows:
            try:
                out[key] = json.loads(payload)
            except ValueError:
                continue
        return out

    def sync_items(self, kind, mapping):
        if not mapping:
            return
        now = time.time()
        rows = [(kind, str(key), (payload or {}).get("signature"),
                 (payload or {}).get("fingerprint"),
                 json.dumps(payload, ensure_ascii=False), now)
                for key, payload in mapping.items() if isinstance(payload, dict)]
        with self.lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO items VALUES (?,?,?,?,?,?)", rows)
            self.conn.commit()

    def count_items(self, kind):
        with self.lock:
            row = self.conn.execute(
                "SELECT COUNT(*) FROM items WHERE kind=?", (kind,)).fetchone()
        return row[0] if row else 0

    def import_legacy_items(self, kind, legacy):
        """Import a legacy JSON cache dict once (only into an empty table)."""
        if not legacy or self.count_items(kind):
            return False
        self.sync_items(kind, legacy)
        return True

    # -- lookups (provider search cache) ------------------------------------
    def lookup_get(self, name, key, ttl=86400):
        with self.lock:
            row = self.conn.execute(
                "SELECT value, stored_at FROM lookups WHERE name=? AND key=?",
                (name, key)).fetchone()
        if not row:
            return None
        value_json, stored_at = row
        if ttl is not None and time.time() - stored_at >= ttl:
            return None
        try:
            return json.loads(value_json)
        except ValueError:
            return None

    def lookup_put(self, name, key, value):
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO lookups VALUES (?,?,?,?)",
                (name, key, json.dumps(value, ensure_ascii=False), time.time()),
            )
            self.conn.commit()

    def lookup_count(self, name=None):
        with self.lock:
            if name:
                row = self.conn.execute(
                    "SELECT COUNT(*) FROM lookups WHERE name=?", (name,)).fetchone()
            else:
                row = self.conn.execute("SELECT COUNT(*) FROM lookups").fetchone()
        return row[0] if row else 0

    def import_legacy_lookups(self, lookup_dir):
        """Import legacy <name>.json lookup files once."""
        with self.lock:
            if self._meta_get("legacy_lookups_imported"):
                return 0
        imported = 0
        try:
            filenames = os.listdir(lookup_dir)
        except OSError:
            filenames = []
        with self.lock:
            for filename in filenames:
                if not filename.endswith(".json"):
                    continue
                name = filename[:-5]
                path = os.path.join(lookup_dir, filename)
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        store = json.load(fh)
                except (OSError, ValueError):
                    continue
                if not isinstance(store, dict):
                    continue
                for key, entry in store.items():
                    if isinstance(entry, dict) and "value" in entry:
                        self.conn.execute(
                            "INSERT OR IGNORE INTO lookups VALUES (?,?,?,?)",
                            (name, key, json.dumps(entry["value"], ensure_ascii=False),
                             float(entry.get("at") or time.time())),
                        )
                        imported += 1
            self._meta_set("legacy_lookups_imported", "1")
            self.conn.commit()
        return imported

    def export_bytes(self):
        """Checkpoint WAL and return the whole DB file as bytes."""
        with self.lock:
            try:
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            with open(self.db_path, "rb") as fh:
                return fh.read()

    def delete_item(self, kind, key):
        with self.lock:
            self.conn.execute(
                "DELETE FROM items WHERE kind=? AND key=?", (kind, str(key)))
            self.conn.commit()

    # -- decisions (user triage overrides, keyed by decision key) ----------
    def put_decision(self, kind, key, decision):
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO decisions VALUES (?,?,?,?)",
                (kind, str(key), json.dumps(decision, ensure_ascii=False), time.time()))
            self.conn.commit()

    def get_decision(self, kind, key):
        with self.lock:
            row = self.conn.execute(
                "SELECT decision FROM decisions WHERE kind=? AND key=?",
                (kind, str(key))).fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None

    def load_decisions(self, kind):
        with self.lock:
            rows = self.conn.execute(
                "SELECT key, decision FROM decisions WHERE kind=?", (kind,)).fetchall()
        out = {}
        for key, payload in rows:
            try:
                out[key] = json.loads(payload)
            except ValueError:
                continue
        return out

    def delete_decision(self, kind, key):
        with self.lock:
            self.conn.execute(
                "DELETE FROM decisions WHERE kind=? AND key=?", (kind, str(key)))
            self.conn.commit()

    # -- ranked candidates (persisted per item) ------------------------------
    def put_candidates(self, kind, key, candidates):
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO candidates VALUES (?,?,?,?)",
                (kind, str(key), json.dumps(candidates, ensure_ascii=False), time.time()))
            self.conn.commit()

    def get_candidates(self, kind, key):
        with self.lock:
            row = self.conn.execute(
                "SELECT candidates FROM candidates WHERE kind=? AND key=?",
                (kind, str(key))).fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None

    # -- action log (quarantine etc., for undo) --------------------------------
    def log_action(self, kind, detail):
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO actions(kind, detail, created_at) VALUES (?,?,?)",
                (kind, json.dumps(detail, ensure_ascii=False), time.time()))
            self.conn.commit()
            return cur.lastrowid

    def get_action(self, action_id):
        with self.lock:
            row = self.conn.execute(
                "SELECT kind, detail FROM actions WHERE id=?", (action_id,)).fetchone()
        if not row:
            return None
        try:
            return row[0], json.loads(row[1])
        except ValueError:
            return None

    def update_action(self, action_id, detail):
        with self.lock:
            self.conn.execute(
                "UPDATE actions SET detail=? WHERE id=?",
                (json.dumps(detail, ensure_ascii=False), action_id))
            self.conn.commit()

    # -- scan snapshots (availability history, keep newest 2 per kind) -----
    def put_snapshot(self, kind, payload):
        with self.lock:
            self.conn.execute(
                "INSERT INTO snapshots(kind, taken_at, payload) VALUES (?,?,?)",
                (kind, str(payload.get("taken_at") or ""), json.dumps(payload, ensure_ascii=False)))
            self.conn.execute(
                "DELETE FROM snapshots WHERE kind=? AND id NOT IN "
                "(SELECT id FROM snapshots WHERE kind=? ORDER BY id DESC LIMIT 2)",
                (kind, kind))
            self.conn.commit()

    def load_snapshots(self, kind):
        with self.lock:
            rows = self.conn.execute(
                "SELECT taken_at, payload FROM snapshots WHERE kind=? ORDER BY id DESC",
                (kind,)).fetchall()
        out = []
        for taken_at, payload in rows:
            try:
                data = json.loads(payload)
            except ValueError:
                continue
            data.setdefault("taken_at", taken_at)
            out.append(data)
        return out

    # -- wanted list ---------------------------------------------------------
    def add_wanted(self, kind, title, year="", artist=""):
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO wanted(kind, title, year, artist, status, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (kind, str(title), str(year or ""), str(artist or ""), "pending", time.time()))
            self.conn.commit()
            return cur.lastrowid

    def list_wanted(self, kind=None):
        with self.lock:
            if kind:
                rows = self.conn.execute(
                    "SELECT id, kind, title, year, artist, providers, status, "
                    "created_at, last_checked_at FROM wanted WHERE kind=? ORDER BY id",
                    (kind,)).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT id, kind, title, year, artist, providers, status, "
                    "created_at, last_checked_at FROM wanted ORDER BY id").fetchall()
        out = []
        for r in rows:
            try:
                providers = json.loads(r[5]) if r[5] else []
            except ValueError:
                providers = []
            out.append({"id": r[0], "kind": r[1], "title": r[2], "year": r[3] or "",
                        "artist": r[4] or "", "providers": providers,
                        "status": r[6], "created_at": r[7], "last_checked_at": r[8]})
        return out

    def update_wanted_check(self, wanted_id, providers, status):
        with self.lock:
            self.conn.execute(
                "UPDATE wanted SET providers=?, status=?, last_checked_at=? WHERE id=?",
                (json.dumps(list(providers), ensure_ascii=False), status, time.time(), wanted_id))
            self.conn.commit()

    def delete_wanted(self, wanted_id):
        with self.lock:
            self.conn.execute("DELETE FROM wanted WHERE id=?", (wanted_id,))
            self.conn.commit()

    def put_history(self, source, payload):
        with self.lock:
            self._meta_set(f"history:{source}", json.dumps(payload, ensure_ascii=False))
            self.conn.commit()

    def load_histories(self):
        with self.lock:
            rows = self.conn.execute(
                "SELECT key, value FROM meta WHERE key LIKE 'history:%'").fetchall()
        out = {}
        for key, value in rows:
            try:
                out[key.split(":", 1)[1]] = json.loads(value)
            except (ValueError, TypeError):
                continue
        return out

    def close(self):
        with self.lock:
            self.conn.close()
