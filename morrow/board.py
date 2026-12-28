"""SQLite board adapted from xiaok/hermes-autonomous. See docs/upstream/."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger

SCHEMA = """
CREATE TABLE IF NOT EXISTS followups (
 id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, chat_id INTEGER NOT NULL,
 subject TEXT NOT NULL, hint TEXT NOT NULL, source_id TEXT NOT NULL,
 origin TEXT NOT NULL, revisit_at REAL, expires_at REAL NOT NULL,
 status TEXT DEFAULT 'active', checks INTEGER DEFAULT 0, last_checked REAL,
 note TEXT, created_at REAL, sent_at REAL, sent_msg_id INTEGER, outcome TEXT,
 errors INTEGER DEFAULT 0, sends INTEGER NOT NULL DEFAULT 0, sent_text TEXT NOT NULL DEFAULT '', UNIQUE(chat_id,key)
);
"""
CHANGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_checks(
 topic INTEGER REFERENCES followups(id) ON DELETE CASCADE, path TEXT, key TEXT,
 ready REAL DEFAULT 0, attempts INTEGER DEFAULT 0,
 PRIMARY KEY(topic,path,key),
 FOREIGN KEY(path,key) REFERENCES records(path,key) ON DELETE CASCADE
);
CREATE TRIGGER IF NOT EXISTS finish_memory_checks AFTER UPDATE OF status ON followups
WHEN NEW.status IN ('closed','failed') BEGIN
 DELETE FROM memory_checks WHERE topic=NEW.id;
END;
"""


def next_occurrence(rule, after):
    if "interval_seconds" in rule:
        seconds = rule["interval_seconds"]
        start = rule["first_at"]
        periods = max(0, int((after - start) // seconds) + 1)
        return start + periods * seconds
    timezone = rule["timezone"]
    trigger = CronTrigger.from_crontab(rule["cron"], timezone=ZoneInfo(timezone))
    date = trigger.get_next_fire_time(
        None, datetime.fromtimestamp(int(after) + 1, ZoneInfo(timezone))
    )
    if date is None:
        raise ValueError("schedule has no future occurrence")
    return date.timestamp()


DUE_SQL = """status='active' AND revisit_at IS NOT NULL AND revisit_at<=?
 AND (sent_at IS NULL OR sent_at<revisit_at)"""
UPSERT = """INSERT INTO followups(key,subject,hint,source_id,origin,revisit_at,expires_at,created_at,chat_id)
 VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(chat_id,key) DO UPDATE SET
 subject=excluded.subject,hint=excluded.hint,source_id=excluded.source_id,
 revisit_at=excluded.revisit_at,expires_at=excluded.expires_at,status='active',errors=0
 WHERE (followups.status='active' OR (followups.status='waiting' AND
 followups.source_id!=excluded.source_id)) AND followups.origin=excluded.origin RETURNING id"""
DELIVERED = """UPDATE followups SET sent_at=?,sent_msg_id=?,sent_text=?,sends=sends+1,
 revisit_at=NULL,status=CASE WHEN origin='explicit' THEN 'closed' ELSE 'waiting' END,
 outcome='delivered' WHERE id=?"""
CLOSE = "UPDATE followups SET status='closed',note=?,revisit_at=NULL WHERE id=?"


def gate(cfg, now, paused, last_owner, sends, origin):
    """Exact next permissible time, or None while paused. All send paths share this gate."""
    if origin == "explicit":
        return now
    if paused:
        return None
    tz = ZoneInfo(cfg.timezone)
    earliest = max(
        [now]
        + ([last_owner + cfg.active_seconds] if last_owner is not None else [])
        + ([max(sends) + cfg.cooldown_seconds] if sends else [])
    )
    local = datetime.fromtimestamp(earliest, tz)
    if sum(datetime.fromtimestamp(x, tz).date() == local.date() for x in sends) >= cfg.daily_limit:
        local = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if (local.hour - cfg.quiet_start) % 24 < (cfg.quiet_end - cfg.quiet_start) % 24:
        if local.hour >= cfg.quiet_end:
            local += timedelta(days=1)
        local = local.replace(hour=cfg.quiet_end, minute=0, second=0, microsecond=0)
    return local.timestamp()
