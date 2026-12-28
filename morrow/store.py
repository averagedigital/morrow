import hashlib
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path

from . import board

BASE = ("MEMORY.md", "current.md", "hypotheses.md")
SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox(id INTEGER PRIMARY KEY,received REAL NOT NULL,payload TEXT,
 chat_id INTEGER, status TEXT DEFAULT 'pending',attempts INTEGER DEFAULT 0,ready REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY,body TEXT NOT NULL,blob TEXT);
CREATE TABLE IF NOT EXISTS sticker_library(
 alias TEXT PRIMARY KEY, unique_id TEXT NOT NULL UNIQUE, file_id TEXT NOT NULL,
 source TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
 request TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS sources_blob ON sources(blob);
CREATE TABLE IF NOT EXISTS records(path TEXT,key TEXT,body TEXT,PRIMARY KEY(path,key));
CREATE TABLE IF NOT EXISTS forgotten_albums(chat_id INTEGER,album TEXT,PRIMARY KEY(chat_id,album));
CREATE TABLE IF NOT EXISTS forgotten_messages(chat_id INTEGER,id INTEGER,PRIMARY KEY(chat_id,id));
CREATE TABLE IF NOT EXISTS topic_sources(topic INTEGER,source TEXT,PRIMARY KEY(topic,source));
CREATE TABLE IF NOT EXISTS revisions(id INTEGER PRIMARY KEY,path TEXT,key TEXT,body TEXT);
CREATE TABLE IF NOT EXISTS dirty(path TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,chat_id INTEGER,role TEXT,text TEXT,telegram_id INTEGER,deps TEXT);
CREATE TABLE IF NOT EXISTS owner_feedback(message INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,stamp INTEGER,event INTEGER,emoji TEXT);
CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY,chat_id INTEGER,text TEXT,status TEXT,topic INTEGER,created REAL,
 refs TEXT,telegram_id INTEGER,origin TEXT,presentation TEXT);
CREATE TABLE IF NOT EXISTS reactions(event INTEGER PRIMARY KEY,chat INTEGER,mid INTEGER,emoji TEXT,attempts INTEGER DEFAULT 0,ready REAL DEFAULT 0,status TEXT DEFAULT 'pending');
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY,v TEXT);
CREATE TRIGGER IF NOT EXISTS brief_delete AFTER DELETE ON messages BEGIN
 DELETE FROM kv WHERE k='brief:'||OLD.chat_id;
END;
CREATE TRIGGER IF NOT EXISTS brief_edit AFTER UPDATE OF text ON messages BEGIN
 DELETE FROM kv WHERE k='brief:'||OLD.chat_id;
END;
"""


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pending-", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    os.replace(tmp, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def pack(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.memory = self.root / "memory"
        self.blobs = self.root / "sources"
        for p in (self.memory, self.memory / "people", self.memory / "episodes", self.blobs):
            if p.is_symlink():
                raise ValueError("symlink in data directory")
            p.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "app.sqlite", timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA + board.SCHEMA + board.CHANGE_SCHEMA)
        with self.db:
            if "recurrence" not in {
                r["name"] for r in self.db.execute("PRAGMA table_info(followups)")
            }:
                self.db.execute("ALTER TABLE followups ADD COLUMN recurrence TEXT")
            if "presentation" not in {
                r["name"] for r in self.db.execute("PRAGMA table_info(outbox)")
            }:
                self.db.execute("ALTER TABLE outbox ADD COLUMN presentation TEXT")
            self.db.execute("DELETE FROM outbox WHERE topic IS NOT NULL AND status='pending'")
            for row in self.db.execute(
                "SELECT DISTINCT f.*, o.created AS attempted_at FROM followups f JOIN outbox o ON o.topic=f.id WHERE o.status='attempted' AND f.status='active' AND f.recurrence IS NOT NULL"
            ).fetchall():
                self.advance_repeat(row, row["attempted_at"], "unknown")
            self.db.execute("UPDATE outbox SET status='unknown' WHERE status='attempted'")
            self.db.execute("""UPDATE followups SET status='waiting',revisit_at=NULL,outcome='unknown'
             WHERE id IN (SELECT topic FROM outbox WHERE status='unknown') AND status='active' AND recurrence IS NULL""")
            self.db.executemany(
                "INSERT OR IGNORE INTO dirty VALUES(?)",
                [(p,) for p in BASE if not self.path(p).exists()],
            )
        self.flush()
        self.clean_blobs()
        for directory in (self.memory, self.blobs):
            for tmp in directory.rglob(".pending-*"):
                tmp.unlink()

    def close(self):
        self.db.close()

    def path(self, name):
        if name not in BASE and not re.fullmatch(
            r"(?:episodes/[\w-]{1,80}|people/participant-[1-9]\d{0,18})\.md", name
        ):
            raise ValueError("invalid memory path")
        dest = self.memory / name
        if dest.resolve() != dest or not dest.is_relative_to(self.memory):
            raise ValueError("invalid memory path")
        return dest

    def value(self, k, default=None):
        row = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row[0] if row else default

    def set(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, str(v)))

    def source(self, sid):
        row = self.db.execute("SELECT body FROM sources WHERE id=?", (sid,)).fetchone()
        return json.loads(row[0]) if row else None

    def sticker_page(self, offset=0):
        if offset < 0:
            raise ValueError("invalid sticker offset")
        return [
            dict(r)
            for r in self.db.execute(
                """SELECT l.alias, json_extract(s.body,'$.extraction') AS description,
                      json_extract(s.body,'$.sticker_view') AS view
               FROM sticker_library l JOIN sources s ON s.id=l.source
               ORDER BY l.alias LIMIT 24 OFFSET ?""",
                (offset,),
            )
        ]

    def library_sticker(self, alias):
        return self.db.execute("SELECT * FROM sticker_library WHERE alias=?", (alias,)).fetchone()

    def topic(self, tid):
        row = self.db.execute("SELECT * FROM followups WHERE id=?", (tid,)).fetchone()
        return dict(row) if row else None

    def advance_repeat(self, topic, now, outcome):
        if not topic["recurrence"]:
            return
        rule = json.loads(topic["recurrence"])
        when = board.next_occurrence(rule, now)
        active = when < topic["expires_at"]
        self.db.execute(
            "UPDATE followups SET revisit_at=?,status=?,errors=0,outcome=? WHERE id=?",
            (when if active else None, "active" if active else "closed", outcome, topic["id"]),
        )

    def history(self, chat_id=None, *, limit=20):
        if not 1 <= limit <= 80:
            raise ValueError("history limit must be between 1 and 80")
        return [
            dict(r)
            for r in reversed(
                self.db.execute(
                    "SELECT role,substr(text,1,2000) AS text,telegram_id,deps,emoji FROM messages LEFT JOIN owner_feedback ON message=messages.id WHERE (? IS NULL OR chat_id=?) ORDER BY id DESC LIMIT ?",
                    (chat_id, chat_id, limit),
                ).fetchall()
            )
        ]

    def dependencies(self, ids):
        result = set(ids)
        for sid in ids:
            src = self.source(sid)
            parent = (
                src.get("metadata", {}).get("reply_to_message", {}).get("message_id")
                if src
                else None
            )
            if parent is not None:
                for row in self.db.execute(
                    "SELECT deps FROM messages WHERE chat_id=? AND telegram_id=?",
                    (src["sender_id"], parent),
                ):
                    result.update(json.loads(row[0]))
        return sorted(result)

    def style(self, chat_id):
        rows = self.db.execute(
            """SELECT json_extract(body,'$.text') AS sample,
            json_extract(body,'$.direct_voice') AS voice, json_extract(body,'$.extraction') AS transcript
            FROM sources WHERE json_extract(body,'$.sender_id')=? AND json_extract(body,'$.forwarded')=0
            AND json_extract(body,'$.status')='ready' AND (coalesce(json_extract(body,'$.file'),'')=''
            OR json_extract(body,'$.direct_voice')=1) ORDER BY rowid DESC LIMIT 12""",
            (chat_id,),
        )
        samples = [(r["transcript"] if r["voice"] else r["sample"]) or "" for r in rows]
        return [t[:320] for t in reversed(samples) if t and not t.startswith("/")]

    def add_blob(self, data):
        digest = hashlib.sha256(data).hexdigest()
        dest = self.blobs / digest
        if not dest.exists():
            atomic(dest, data)
        return digest

    def clean_blobs(self):
        for dest in self.blobs.iterdir():
            if (
                re.fullmatch(r"[a-f0-9]{64}", dest.name)
                and not self.db.execute(
                    "SELECT 1 FROM sources WHERE blob=? LIMIT 1", (dest.name,)
                ).fetchone()
            ):
                dest.unlink()

    def record(self, path, key, body):
        self.path(path)
        body["dependencies"] = self.dependencies(body["evidence_ids"])
        previous = self.db.execute(
            "SELECT body FROM records WHERE path=? AND key=?", (path, key)
        ).fetchone()
        if previous:
            prior = json.loads(previous[0])
            body["evidence_ids"] = sorted(set(prior["evidence_ids"] + body["evidence_ids"]))
            body["dependencies"] = sorted(
                set(prior.get("dependencies", prior["evidence_ids"]) + body["dependencies"])
            )
            if prior == body:
                return
            self.db.execute(
                "INSERT INTO revisions(path,key,body) VALUES(?,?,?)", (path, key, previous[0])
            )
        self.db.execute(
            "INSERT INTO records VALUES(?,?,?) ON CONFLICT(path,key) DO UPDATE SET body=excluded.body",
            (path, key, pack(body)),
        )
        if (
            path in ("MEMORY.md", "current.md")
            and self.db.execute(
                "SELECT sum(length(body)+length(key)+16) FROM records WHERE path=?", (path,)
            ).fetchone()[0]
            > 8000
        ):
            raise ValueError("summary budget exceeded: shorten or consolidate current entries")
        self.db.execute("INSERT OR IGNORE INTO dirty VALUES(?)", (path,))
        if path.startswith(("episodes/", "people/")):
            self.db.execute("INSERT OR IGNORE INTO dirty VALUES('MEMORY.md')")
        self.set("changed", 1)
        return True

    def flush(self):
        for (name,) in self.db.execute("SELECT path FROM dirty").fetchall():
            dest = self.path(name)
            rows = self.db.execute(
                "SELECT key,body FROM records WHERE path=? ORDER BY key", (name,)
            ).fetchall()
            if rows or name in BASE:
                lines = ["# " + dest.stem, ""]
                if name == "MEMORY.md":
                    lines += list(BASE[1:]) + [
                        p[0]
                        for p in self.db.execute(
                            "SELECT DISTINCT path FROM records WHERE path LIKE 'episodes/%' OR path LIKE 'people/%' ORDER BY rowid DESC LIMIT 32"
                        )
                    ]
                for key, raw in rows:
                    data = json.loads(raw)
                    lines.extend(
                        [
                            "",
                            f"## {key}",
                            data["text"],
                            pack({k: v for k, v in data.items() if k != "text"}),
                        ]
                    )
                atomic(dest, ("\n".join(lines) + "\n").encode())
            else:
                dest.unlink(missing_ok=True)
            with self.db:
                self.db.execute("DELETE FROM dirty WHERE path=?", (name,))

    def forget(self, ids):
        from .lab import clear_archives

        clear_archives()
        ids = set(ids)
        if not ids:
            raise ValueError("missing source")
        with self.db:
            mids = set()
            for sid in ids:
                row = self.db.execute(
                    "SELECT payload FROM inbox WHERE id=?", (int(sid[1:]),)
                ).fetchone()
                if not row or not row[0]:
                    raise ValueError("unknown source")
                update = json.loads(row[0])
                m = update.get("message") or update["edited_message"]
                mids.add((m["chat"]["id"], m["message_id"]))
            # Remove all editions of the same Telegram message. Remember only technical IDs.
            for row in self.db.execute(
                "SELECT chat_id,telegram_id,deps FROM messages WHERE role='assistant'"
            ):
                if ids.intersection(json.loads(row["deps"])):
                    mids.add((row["chat_id"], row["telegram_id"]))
            self.db.executemany("INSERT OR IGNORE INTO forgotten_messages VALUES(?,?)", mids)
            for row in self.db.execute(
                "SELECT id,payload FROM inbox WHERE payload IS NOT NULL"
            ).fetchall():
                update = json.loads(row["payload"])
                message = update.get("message") or update["edited_message"]
                if (message["chat"]["id"], message["message_id"]) in mids:
                    ids.add("u" + str(row["id"]))
                elif (
                    message["chat"]["id"],
                    message.get("reply_to_message", {}).get("message_id"),
                ) in mids:
                    message.pop("reply_to_message", None)
                    message.pop("quote", None)
                    self.db.execute(
                        "UPDATE inbox SET payload=? WHERE id=?", (pack(update), row["id"])
                    )
                    sid = "u" + str(row["id"])
                    source = self.source(sid)
                    if source:
                        source["metadata"].pop("reply_to_message", None)
                        source["metadata"].pop("quote", None)
                        self.db.execute("UPDATE sources SET body=? WHERE id=?", (pack(source), sid))
            for rid, body in self.db.execute("SELECT id,body FROM revisions").fetchall():
                if ids.intersection(
                    (record := json.loads(body)).get("dependencies", record["evidence_ids"])
                ):
                    self.db.execute("DELETE FROM revisions WHERE id=?", (rid,))
            for path, key, body in self.db.execute("SELECT * FROM records").fetchall():
                if ids.intersection(
                    (record := json.loads(body)).get("dependencies", record["evidence_ids"])
                ):
                    self.db.execute("DELETE FROM records WHERE path=? AND key=?", (path, key))
                    self.db.execute("INSERT OR IGNORE INTO dirty VALUES(?)", (path,))
            self.db.execute("INSERT OR IGNORE INTO dirty VALUES('MEMORY.md')")
            for table, field in (("messages", "deps"), ("outbox", "refs")):
                for rid, refs in self.db.execute(f"SELECT id,{field} FROM {table}").fetchall():
                    if ids.intersection(json.loads(refs)):
                        self.db.execute(f"DELETE FROM {table} WHERE id=?", (rid,))
            for sid in ids:
                self.db.execute("DELETE FROM reactions WHERE event=?", (int(sid[1:]),))
                self.db.execute(
                    "DELETE FROM followups WHERE source_id=? OR id IN (SELECT topic FROM topic_sources WHERE source=?)",
                    (sid, sid),
                )
                self.db.execute(
                    "DELETE FROM topic_sources WHERE topic NOT IN (SELECT id FROM followups)"
                )
                self.db.execute("DELETE FROM sources WHERE id=?", (sid,))
                self.db.execute(
                    "UPDATE inbox SET payload=NULL,status='forgotten' WHERE id=?", (int(sid[1:]),)
                )
            self.set("changed", 1)
        self.flush()
        self.clean_blobs()
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
