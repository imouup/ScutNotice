"""SQLite state; refresh requests are durable and claimed transactionally."""
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone

from .sources import BUILTINS

FETCH_SAMPLE_LIMIT = 10
COLUMNS = "id,title,published_at AS publishedAt,tag,url"
SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
 id TEXT PRIMARY KEY, label TEXT NOT NULL, kind TEXT NOT NULL, url TEXT NOT NULL,
 interval_minutes INTEGER NOT NULL, options TEXT NOT NULL DEFAULT '{}',
 plugin_config_version INTEGER NOT NULL DEFAULT 1, feed_tags TEXT NOT NULL DEFAULT '{}',
 enabled INTEGER NOT NULL DEFAULT 1, builtin INTEGER NOT NULL DEFAULT 0,
 archived INTEGER NOT NULL DEFAULT 0, next_run REAL NOT NULL DEFAULT 0,
 claimed_until REAL, run_token TEXT, last_attempt TEXT, last_success TEXT,
 last_new TEXT, last_count INTEGER, last_error TEXT
);
CREATE TABLE IF NOT EXISTS last_fetch_results (
 source_id TEXT PRIMARY KEY REFERENCES sources(id),
 completed_at TEXT NOT NULL, fetched_count INTEGER, new_count INTEGER,
 sample TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS notices (
 source_id TEXT NOT NULL REFERENCES sources(id), id TEXT NOT NULL,
 title TEXT NOT NULL, published_at TEXT, tag TEXT NOT NULL, url TEXT NOT NULL,
 PRIMARY KEY(source_id, id)
);
CREATE INDEX IF NOT EXISTS notices_recent ON notices(source_id,published_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS notices_global ON notices(published_at DESC,source_id,id DESC);
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT);
"""

def iso_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            old_columns = {row["name"] for row in db.execute("PRAGMA table_info(sources)")}
            if "plugin_config_version" not in old_columns:
                db.execute("ALTER TABLE sources ADD COLUMN plugin_config_version INTEGER NOT NULL DEFAULT 1")
            if "feed_tags" not in old_columns:
                db.execute("ALTER TABLE sources ADD COLUMN feed_tags TEXT NOT NULL DEFAULT '{}'")
            db.executemany("""INSERT OR IGNORE INTO sources
                (id,label,kind,url,interval_minutes,builtin,enabled)
                VALUES(?,?,?,?,60,1,?)""",
                [(ident, label, kind, url, int(kind != "myscut"))
                 for ident, label, kind, url, _, _ in BUILTINS])

    def sources(self, include_archived=False):
        with self.db() as db:
            cond = "" if include_archived else "WHERE archived=0"
            return [dict(row) for row in db.execute(f"SELECT * FROM sources {cond} ORDER BY builtin DESC, rowid")]

    def admin_overview(self):
        """Read scheduler state and the previous completed fetch in one snapshot."""
        with self.db() as db:
            rows = [dict(row) for row in db.execute("""
                SELECT s.*, r.completed_at, r.fetched_count, r.new_count, r.sample
                FROM sources s LEFT JOIN last_fetch_results r ON r.source_id=s.id
                ORDER BY s.rowid
            """)]
        for row in rows:
            completed = row.pop("completed_at")
            fetched = row.pop("fetched_count")
            new = row.pop("new_count")
            sample = row.pop("sample")
            error = row["last_error"]
            # Old databases know the last success/error, but not its sample or new count.
            row["lastFetch"] = None if not (completed or error or row["last_success"]) else {
                "completedAt": completed or (row["last_success"] if not error else None),
                "count": (fetched if completed else row["last_count"]) if not error else None,
                "newCount": new,
                "error": error,
                "sample": json.loads(sample) if sample is not None else [],
            }
        return rows

    def source(self, source_id):
        with self.db() as db:
            row = db.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            return dict(row) if row else None

    def add(self, ident, label, kind, url, interval, options):
        with self.db() as db:
            db.execute("""INSERT INTO sources (id,label,kind,url,interval_minutes,options)
                VALUES (?,?,?,?,?,?)""", (ident, label, kind, url, interval, json.dumps(options)))

    def save_plugin(self, plugin, interval, options):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sources WHERE id=?", (plugin.id,)).fetchone()
            encoded = json.dumps(options, ensure_ascii=False)
            feeds = (json.loads(row["feed_tags"]) if row else {}) | dict(plugin.feeds)
            if not row:
                if plugin.kind != "community":
                    return "not_found"
                db.execute("""INSERT INTO sources
                    (id,label,kind,url,interval_minutes,options,plugin_config_version,feed_tags,enabled)
                    VALUES(?,?,?,?,?,?,?,?,0)""", (plugin.id, plugin.name, plugin.kind, plugin.url, interval,
                                                   encoded, plugin.config_version, json.dumps(feeds)))
                return "created"
            if row["builtin"] or row["archived"] or row["kind"] != plugin.kind:
                return "blocked"
            db.execute("""UPDATE sources SET label=?,url=?,interval_minutes=?,options=?,plugin_config_version=?,
                       feed_tags=?,next_run=0,run_token=NULL,claimed_until=NULL WHERE id=?""",
                       (plugin.name, plugin.url, interval, encoded, plugin.config_version,
                        json.dumps(feeds), plugin.id))
            return "saved"

    def configure(self, ident, action, interval=None):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sources WHERE id=?", (ident,)).fetchone()
            if row is None:
                return "not_found"
            if action == "archive" and row["builtin"]:
                return "builtin"
            if row["archived"] and action != "restore":
                return "archived"
            if action in {"pause", "archive"}:
                db.execute("""UPDATE sources SET enabled=0, archived=?, run_token=NULL, claimed_until=NULL
                           WHERE id=?""", (int(action == "archive"), ident))
            elif action in {"enable", "restore"}:
                db.execute("UPDATE sources SET enabled=1, archived=0, next_run=0 WHERE id=?", (ident,))
            elif action == "refresh":
                if not row["enabled"]:
                    return "paused"
                if row["claimed_until"] and row["claimed_until"] > time.time():
                    return "in_progress"
                db.execute("UPDATE sources SET next_run=0 WHERE id=?", (ident,))
            elif action == "interval":
                db.execute("""UPDATE sources SET interval_minutes=?, next_run=
                           CASE WHEN last_attempt IS NULL OR next_run=0 THEN 0
                           ELSE CAST(strftime('%s',last_attempt) AS REAL) + ? * 60 END
                           WHERE id=?""", (interval, interval, ident))
            return "ok"

    def claim(self, token, now=None, eligible_ids=None):
        now = time.time() if now is None else now
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            candidates = db.execute("""SELECT * FROM sources
             WHERE enabled=1 AND archived=0 AND next_run<=?
              AND (claimed_until IS NULL OR claimed_until<=?)
             ORDER BY next_run, rowid""", (now, now))
            row = next((candidate for candidate in candidates
                        if eligible_ids is None or candidate["id"] in eligible_ids), None)
            if row is None:
                return None
            db.execute("UPDATE sources SET last_attempt=?, claimed_until=?, run_token=? WHERE id=?",
                       (iso_now(), now + 600, token, row["id"]))
            source = dict(row)
            source["options"] = json.loads(source["options"])
            return source

    @staticmethod
    def _insert(db, ident, items):
        count = 0
        for item in items:
            fields = (item["title"], item["publishedAt"], item["tag"], item["url"], ident, item["id"])
            new = db.execute("""INSERT OR IGNORE INTO notices(title,published_at,tag,url,source_id,id)
                                VALUES (?,?,?,?,?,?)""", fields)
            count += new.rowcount
        return count

    def release(self, ident, token):
        with self.db() as db:
            db.execute("""UPDATE sources SET next_run=0, claimed_until=NULL, run_token=NULL
                          WHERE id=? AND run_token=?""", (ident, token))

    def finish(self, ident, token, items=(), error=None, feeds=()):
        now = iso_now()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sources WHERE id=? AND run_token=? AND enabled=1 AND archived=0",
                             (ident, token)).fetchone()
            if not row:
                return
            changes = None if error else self._insert(db, ident, items)
            if changes is not None and feeds:
                db.execute("UPDATE sources SET feed_tags=? WHERE id=?",
                           (json.dumps(json.loads(row["feed_tags"]) | dict(feeds)), ident))
            sample = [] if changes is None else [
                {key: item[key] for key in ("title", "url", "publishedAt")}
                for item in items[:FETCH_SAMPLE_LIMIT]
            ]
            db.execute("""INSERT INTO last_fetch_results
                       (source_id,completed_at,fetched_count,new_count,sample) VALUES(?,?,?,?,?)
                       ON CONFLICT(source_id) DO UPDATE SET completed_at=excluded.completed_at,
                       fetched_count=excluded.fetched_count,new_count=excluded.new_count,sample=excluded.sample""",
                       (ident, now, len(items) if changes is not None else None, changes,
                        json.dumps(sample, ensure_ascii=False)))
            # A failed grab never modifies the last good snapshot or timestamps.
            db.execute("""UPDATE sources SET next_run=?, claimed_until=NULL, run_token=NULL,
                       last_success=CASE WHEN ? IS NULL THEN ? ELSE last_success END,
                       last_new=CASE WHEN ?>0 THEN ? ELSE last_new END,
                       last_count=COALESCE(?,last_count), last_error=? WHERE id=?""",
                       (time.time() + row["interval_minutes"] * 60, error, now, changes, now,
                        len(items) if changes is not None else None, error, ident))

    def import_rows(self, by_source, prior_updated):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            count = sum(self._insert(db, ident, items) for ident, items in by_source.items())
            if prior_updated:
                db.execute("INSERT OR IGNORE INTO metadata VALUES ('legacy_updated',?)", (prior_updated,))
            return count

    def updated(self):
        with self.db() as db:
            return db.execute("""SELECT MAX(ts) FROM
                              (SELECT last_new AS ts FROM sources
                               UNION ALL SELECT value AS ts FROM metadata WHERE key='legacy_updated')""").fetchone()[0]

    def latest_fetch_at(self):
        with self.db() as db:
            return db.execute("""SELECT MAX(COALESCE(r.completed_at, s.last_success))
                                 FROM sources s LEFT JOIN last_fetch_results r ON r.source_id=s.id
                                 WHERE s.archived=0""").fetchone()[0]

    def notices(self, source_id=None, tag=None, limit=None, offset=0):
        # Archive unplugs a plugin, but keeps its original RSS link and history usable.
        where, params = [], []
        if source_id is not None:
            where.append("source_id=?")
            params.append(source_id)
        if tag is not None:
            where.append("tag=?")
            params.append(tag)
        sql = f"SELECT source_id AS source, {COLUMNS} FROM notices"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY published_at DESC,source_id,id DESC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params += [limit, offset]
        with self.db() as db:
            return [dict(row) for row in db.execute(sql, params)]
