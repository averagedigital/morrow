import asyncio
from types import SimpleNamespace

import pytest

from morrow.runtime import poll


async def test_failed_commit_does_not_acknowledge():
    offsets = []
    raw = SimpleNamespace(update_id=7, model_dump=lambda **kwargs: {"update_id": 7})

    class Bot:
        async def get_updates(self, offset, **kwargs):
            offsets.append(offset)
            if len(offsets) > 1:
                raise AssertionError("advanced past failed durable commit")
            return [raw]

    class Service:
        def accept(self, row):
            raise OSError("disk full")

    with pytest.raises(OSError):
        await poll(Bot(), Service(), asyncio.Event())
    assert offsets == [None]


async def test_scheduler_sqlite_restart_keeps_one_stable_job(tmp_path):
    import time

    from morrow import board
    from morrow.config import Settings
    from morrow.runtime import Schedule
    from morrow.service import Service
    from morrow.store import Store

    cfg = Settings(
        telegram_owner_id=9,
        telegram_bot_token="dummy",
    )
    store = Store(tmp_path)
    svc = Service(cfg, store, None, None)
    now = time.time()
    with store.db:
        store.db.execute(
            board.UPSERT,
            ("topic", "meeting", "result", "u1", "explicit", now + 3600, now + 7200, now, 9),
        )
    for _ in range(2):
        jobs = Schedule(svc)
        jobs.scheduler.start(paused=True)
        jobs.sync()
        jobs.sync()
        assert [(j.id, j.args) for j in jobs.scheduler.get_jobs()] == [("review-1", (1,))]
        jobs.scheduler.shutdown()
        await asyncio.sleep(0)


async def test_poll_preserves_telegram_sender_for_owner_filter():
    from aiogram.types import Update

    from morrow.service import owned_message

    update = Update.model_validate(
        {
            "update_id": 8,
            "message": {
                "message_id": 8,
                "date": 1700000000,
                "from": {"id": 11, "is_bot": False, "first_name": "Test"},
                "chat": {"id": 11, "type": "private"},
                "text": "hello",
            },
        }
    )
    stop = asyncio.Event()

    class Bot:
        async def get_updates(self, **kwargs):
            return [update]

    class Inbox:
        def accept(self, payload):
            stop.set()
            assert owned_message(payload, {11}) is not None

    await poll(Bot(), Inbox(), stop)


async def test_network_timeout_does_not_stop_polling_or_advance_offset():
    from aiogram.exceptions import TelegramNetworkError
    from aiogram.methods import GetUpdates

    stop = asyncio.Event()
    offsets = []
    accepted = []

    class Bot:
        async def get_updates(self, offset, allowed_updates, **kwargs):
            assert "message_reaction" in allowed_updates
            offsets.append(offset)
            if len(offsets) == 1:
                raise TelegramNetworkError(GetUpdates(), "network timeout")
            stop.set()
            return [SimpleNamespace(update_id=9, model_dump=lambda **kw: {"update_id": 9})]

    await asyncio.wait_for(poll(Bot(), SimpleNamespace(accept=accepted.append), stop), 6)
    assert offsets == [None, None]
    assert accepted == [{"update_id": 9}]


async def test_busy_orchestrator_handles_questions_and_queues_changes(tmp_path):
    import json
    from unittest.mock import AsyncMock

    from test_service import Telegram, envelope

    from morrow.config import Settings
    from morrow.intent import Intent
    from morrow.runtime import pulse
    from morrow.service import Service
    from morrow.store import Store

    release = asyncio.Event()
    calls = []

    async def run(ctx):
        text = ctx.sources[0]["text"]
        calls.append(text)
        if text != "second":
            await release.wait()
        return dict(message=text, evidence_ids=[])

    async def classify(text, *args):
        return Intent.plain("develop" if text == "change" else "talk")

    agent = SimpleNamespace(run=run, intent=AsyncMock(side_effect=classify))
    svc = Service(
        Settings(telegram_owner_id=27, telegram_bot_token="fake"),
        Store(tmp_path),
        Telegram(),
        agent,
    )
    for i, text in enumerate(["long", "first", "change", "second"], 12):
        svc.accept(envelope(i, text))
    task = asyncio.create_task(pulse(svc))
    primary = asyncio.create_task(svc.process())
    try:
        async with asyncio.timeout(4):
            while not svc.io.sent:
                await asyncio.sleep(0.01)
        assert svc.io.sent == ["second"]
        assert sorted(calls) == ["first", "long", "second"]
        layout = svc.store.db.execute(
            "SELECT presentation FROM outbox WHERE id='in:15:0'"
        ).fetchone()
        assert json.loads(layout[0])["reply_parameters"]["message_id"] == 15
        release.set()
        await asyncio.wait_for(primary, 2)
        assert sorted(svc.io.sent) == ["first", "long", "second"]
        assert [row["id"] for row in svc.pending_group()] == [14]
    finally:
        task.cancel()
        primary.cancel()
        await asyncio.gather(task, primary, return_exceptions=True)


def test_diagnostics_survive_restart_without_exception_content(tmp_path):
    from morrow.diagnostics import recent, record

    try:
        raise RuntimeError("private message")
    except RuntimeError as err:
        record(tmp_path, "poll", err)
    event = recent(tmp_path)[-1]
    assert event["error"] == "RuntimeError"
    assert event["frames"][-1][0] == "test_runtime.py"
    assert "private message" not in repr(event)
