import asyncio
import logging
import os
import sys
import traceback

if __name__ == "__main__":
    if sys.argv[1:] == ["health"]:
        import time
        from pathlib import Path

        heartbeat = Path(os.environ.get("DATA_DIR", "/data")) / "heartbeat"
        sys.exit(0 if heartbeat.exists() and time.time() - heartbeat.stat().st_mtime < 360 else 1)
    if sys.argv[1:]:
        sys.exit("usage: python -m morrow [health]")
    from pathlib import Path

    from .diagnostics import record

    logging.basicConfig(
        level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    for library in (
        "httpx",
        "httpcore",
        "apscheduler",
        "openai",
        "langchain",
        "langgraph",
        "aiogram",
    ):
        logging.getLogger(library).setLevel(logging.CRITICAL)
    try:
        from .runtime import run

        asyncio.run(run())
    except Exception as exc:
        record(Path(os.environ.get("DATA_DIR", "/data")), "runtime_failed", exc)
        frames = traceback.extract_tb(exc.__traceback__)
        logging.error(
            "startup_or_worker_failed error=%s frames=%s",
            type(exc).__name__,
            [(f.name, f.lineno) for f in frames],
        )
        sys.exit(1)
