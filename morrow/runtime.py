import asyncio
import json
import logging
import os
import signal
import time
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .agent import Agent
from .brief import run as summarize
from .config import Settings
from .diagnostics import record
from .dream import run as dream
from .jobs import promote, results
from .lab import clear_archives
from .service import Context, Service, owned_message
from .speech import Speech
from .store import Store
from .transport import Transport
from .webhook import listen

log = logging.getLogger(__name__)
_active = None


async def poll(bot, service, stop):
    offset = None
    while not stop.is_set():
        try:
            updates = await bot.get_updates(
                offset=offset,
                timeout=15,
                limit=50,
                allowed_updates=["message", "edited_message", "message_reaction"],
            )
        except (
            TelegramNetworkError,
            TelegramServerError,
            TelegramRetryAfter,
        ) as exc:
            if hasattr(service, "store"):
                record(service.store.root, "poll_failed", exc)
            log.warning("poll_network_failure error=%s", type(exc).__name__)
            await asyncio.sleep(exc.retry_after if isinstance(exc, TelegramRetryAfter) else 3)
            continue
        if hasattr(service, "store"):
            with service.store.db:
                service.store.set("poll_ok", service.clock())
        for update in updates:
            service.accept(update.model_dump(mode="json", by_alias=True, exclude_none=True))
            offset = update.update_id + 1


async def wake(topic_id):
    if _active:
        await _active.review(topic_id)
        _active.reconcile()


class Schedule:
    def __init__(self, service):
        self.service = service
        self.scheduler = AsyncIOScheduler(
            timezone="UTC",
            jobstores={
                "default": SQLAlchemyJobStore(
                    url="sqlite:///" + str(service.store.root / "scheduler.sqlite")
                )
            },
        )

    def sync(self):
        now = self.service.clock()
        db = self.service.store.db

        wanted = {}
        for row in db.execute(
            "SELECT id,chat_id,origin,revisit_at,expires_at FROM followups WHERE status='active'"
        ):
            if row["revisit_at"] is not None and not (
                self.service.store.value(f"paused:{row['chat_id']}") == "1"
                and row["origin"] == "autonomous"
            ):
                wanted[f"review-{row['id']}"] = (
                    row["id"],
                    min(row["revisit_at"], row["expires_at"]),
                )
        for job in self.scheduler.get_jobs():
            if job.id not in wanted:
                self.scheduler.remove_job(job.id)
        for jid, (tid, when) in wanted.items():
            job = self.scheduler.get_job(jid)
            if job and job.next_run_time and abs(job.next_run_time.timestamp() - when) < 0.001:
                continue
            self.scheduler.add_job(
                wake,
                "date",
                id=jid,
                args=[tid],
                replace_existing=True,
                run_date=datetime.fromtimestamp(max(now, when), timezone.utc),
                misfire_grace_time=None,
                max_instances=1,
            )


async def concurrent_turn(service, row):
    try:
        update = json.loads(row["payload"])
        m = owned_message(update, service.cfg.owners)
        if (
            not m
            or "message" not in update
            or not m.get("text")
            or m.get("forward_origin")
            or m.get("media_group_id")
            or m["text"].startswith("/")
            or row["ready"] > service.clock()
        ):
            return
        intent = await service.classify(
            m["text"], m["chat"]["id"], m.get("reply_to_message", {}).get("message_id")
        )
        # Leave controls and development on the serial path.
        if intent.action == "talk":
            await service.process_rows([row], classified=intent)
    except Exception as exc:
        record(service.store.root, "concurrent_turn_failed", exc)


async def pulse(service):
    previous = seen = None
    running = service.parallel
    async with asyncio.TaskGroup() as group:
        while True:
            (service.store.root / "heartbeat").touch()
            uid = service.active_update
            if uid != previous:
                previous = seen = uid
            if uid is not None and len(running) < 3:
                rows = service.store.db.execute(
                    "SELECT * FROM inbox WHERE id>? AND status='pending' ORDER BY id LIMIT ?",
                    (seen, 3 - len(running)),
                ).fetchall()
                for row in rows:
                    seen = row["id"]
                    task = group.create_task(concurrent_turn(service, row))
                    running.add(task)
                    task.add_done_callback(running.discard)
            await asyncio.sleep(0.2 if uid is not None else 0.5)


async def report_jobs(service):
    while True:
        await results(service)
        await asyncio.sleep(10)


async def worker(service):
    last_sync = 0
    next_consolidate = time.monotonic() + 300
    while True:
        try:
            promote(service)
            busy = await service.process()
        finally:
            service.active_update = None
        now = time.monotonic()
        if now - last_sync >= 10:
            service.reconcile()
            last_sync = now
        if not busy and now >= next_consolidate:
            next_consolidate = now + 300
            async with service.lock:
                if service.store.value("changed") == "1":
                    try:
                        await service.invoke(Context(service, "consolidate", []))
                    except Exception as exc:
                        log.error("consolidation_failure error=%s", type(exc).__name__)
                    else:
                        with service.store.db:
                            service.store.set("changed", 0)
        await asyncio.sleep(0.05 if busy else 0.5)


async def run():
    global _active
    cfg = Settings(_env_file=".env")
    if cfg.telegram_second_owner_id:
        raise ValueError("one owner required")
    os.umask(0o077)
    clear_archives()
    store = Store(cfg.data_dir)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    async with Bot(cfg.telegram_bot_token.get_secret_value()).context() as bot:
        service = Service(cfg, store, Transport(cfg, bot, Speech()), Agent(cfg))
        service.ui = service.io
        record(store.root, "runtime_started")
        _active = service
        schedule = Schedule(service)
        schedule.scheduler.start(paused=True)
        service.sync_jobs = schedule.sync
        schedule.sync()
        schedule.scheduler.resume()
        ingress = (
            listen(service, stop)
            if cfg.telegram_transport == "webhook"
            else poll(bot, service, stop)
        )
        tasks = [
            asyncio.create_task(coro)
            for coro in (
                ingress,
                worker(service),
                pulse(service),
                summarize(service),
                report_jobs(service),
                dream(service),
                stop.wait(),
            )
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            schedule.scheduler.shutdown(wait=False)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            async with service.lock:
                _active = None
                store.close()
