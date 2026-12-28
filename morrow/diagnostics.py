"""Bounded local event history. Only structured metadata crosses the tool boundary."""

import json
import logging
import traceback
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path


def record(root, event, error=None, **fields):
    data = dict(
        at=datetime.now(timezone.utc).isoformat(), version=Path.cwd().name, event=event, **fields
    )
    if error is not None:
        data["error"] = type(error).__name__
        data["frames"] = [
            (Path(f.filename).name, f.lineno, f.name)
            for f in traceback.extract_tb(error.__traceback__)[-16:]
        ]
    try:
        handler = RotatingFileHandler(root / "events.jsonl", maxBytes=524288, backupCount=2)
        try:
            handler.emit(logging.makeLogRecord({"msg": json.dumps(data, ensure_ascii=False)}))
        finally:
            handler.close()
    except OSError as exc:
        logging.warning("diagnostics_write_failed error=%s", type(exc).__name__)


def recent(root, limit=30, version=""):
    result = []
    for suffix in (".2", ".1", ""):
        path = root / ("events.jsonl" + suffix)
        if path.is_file():
            for line in path.read_text().splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    logging.warning("invalid_diagnostic_record")
                    continue
                if not version or row["version"] == version:
                    result.append(row)
    return result[-min(100, max(1, limit)) :]
