from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from morrow.config import Settings
from morrow.service import Context, Service
from morrow.store import Store, pack

TZ = ZoneInfo("UTC")


def day(n, hour=18):
    return datetime(2026, 11, n, hour, tzinfo=TZ).timestamp()


class Model:
    decision = {"action": "keep", "revisit_at": None}
    message = None

    async def review_change(self, topic, changes, now, timezone):
        assert topic["subject"] == "Встреча"
        assert changes[0]["text"] == "Встреча состоялась"
        return self.decision

    async def run(self, ctx):
        return {"message": self.message, "evidence_ids": [ctx.topic["source_id"]]}


class Telegram:
    def __init__(self):
        self.sent = []

    async def send(self, text, chat_id):
        self.sent.append((chat_id, text))
        return len(self.sent)


@pytest.fixture
def app(tmp_path):
    cfg = Settings(
        telegram_owner_id=11,
        telegram_second_owner_id=22,
        telegram_bot_token="fixture",
    )
    clock, io, model = [day(1, 9)], Telegram(), Model()

    def start():
        return Service(cfg, Store(tmp_path), io, model, lambda: clock[0])

    return start, clock, io, model


def participant(service, uid, chat, explicit=False):
    src = {"id": uid, "sender_id": chat}
    with service.store.db:
        service.store.db.execute("INSERT INTO sources VALUES(?,?,NULL)", (uid, pack(src)))
    return Context(service, "interactive", [src], explicit=explicit)


@pytest.mark.parametrize("action", ["keep", "close", "revisit"])
async def test_shared_memory_wakes_only_autonomous_topic_after_restart(app, action):
    start, clock, io, model = app
    svc = start()
    first = participant(svc, "u1", 11)
    tid = first.schedule("meeting", "u1", "Встреча", "Узнать итог", day(2), day(4))["id"]
    private = participant(svc, "u2", 11, True)
    reminder = private.schedule("remind", "u2", "Личное", "Напомнить", day(2), day(4))["id"]
    second = participant(svc, "u3", 22)
    second.record(
        "episodes/meeting.md", "result", "Встреча состоялась", ["u3"], "reported", "owner", None
    )
    model.decision = {
        "action": action,
        "relevant_sources": ["u3"] if action == "revisit" else [],
        "revisit_at": datetime.fromtimestamp(day(1, 12), TZ).isoformat()
        if action == "revisit"
        else None,
    }
    svc.store.close()
    svc = start()
    assert await svc.process()
    assert io.sent == [] and svc.store.topic(reminder)["revisit_at"] == day(2)
    topic = svc.store.topic(tid)
    if action == "revisit":
        assert topic["revisit_at"] == day(1, 12)
        clock[0] = topic["revisit_at"]
        model.message = "Обсудим, как всё прошло?"
        await svc.review(tid)
        assert io.sent == [(11, model.message)]
    elif action == "close":
        assert topic["status"] == "closed"
        clock[0] = day(2)
        await svc.review(tid)
        assert io.sent == []
    else:
        assert topic["revisit_at"] == day(2)
    assert not await svc.process()


async def test_weekly_series_survives_silent_sent_restart_and_cancellation(app):
    start, clock, io, model = app
    svc = start()
    ctx = participant(svc, "u1", 11, True)
    tid = ctx.repeat("diary", "u1", "Наша неделя", "Прислать, если есть новости", "0 18 * * sun")[
        "id"
    ]
    assert svc.store.topic(tid)["revisit_at"] == day(1)
    clock[0] = day(1)
    await svc.review(tid)
    assert io.sent == [] and svc.store.topic(tid)["revisit_at"] == day(8)
    svc.store.close()
    svc = start()
    model.message = "На этой неделе вы выбрали маршрут."
    clock[0] = day(8)
    await svc.review(tid)
    await svc.review(tid)
    assert io.sent == [(11, model.message)] and svc.store.topic(tid)["revisit_at"] == day(15)
    other = participant(svc, "u2", 22)
    with pytest.raises(ValueError):
        other.close(tid)
    with pytest.raises(ValueError):
        other.repeat("other", "u2", "Дневник", "Прислать", "* * * * *")
    ctx = Context(svc, "interactive", [svc.store.source("u1")])
    ctx.close(tid)
    clock[0] = day(15)
    await svc.review(tid)
    assert len(io.sent) == 1


async def test_due_review_checks_pending_memory_before_sending(app):
    start, clock, io, model = app
    svc = start()
    first = participant(svc, "u1", 11)
    tid = first.schedule("meeting", "u1", "Встреча", "Итог", day(2), day(4))["id"]
    second = participant(svc, "u2", 22)
    second.record("current.md", "result", "Встреча состоялась", ["u2"], "reported", "owner", None)
    clock[0] = day(2)
    model.decision = {"action": "close", "revisit_at": None}
    model.message = "Как встреча?"
    await svc.review(tid)
    assert io.sent == [] and svc.store.topic(tid)["status"] == "closed"


async def test_failed_change_review_preserves_due_review_and_expiry(app):
    start, clock, io, model = app
    svc = start()
    first = participant(svc, "u1", 11)
    tid = first.schedule("meeting", "u1", "Встреча", "Итог", day(2), day(4))["id"]
    second = participant(svc, "u2", 22)
    second.record("current.md", "result", "Встреча состоялась", ["u2"], "reported", "owner", None)
    model.decision = {
        "action": "revisit",
        "revisit_at": datetime.fromtimestamp(day(8), TZ).isoformat(),
        "relevant_sources": ["u2"],
    }
    await svc.process()
    assert svc.store.topic(tid)["expires_at"] == day(4)
    assert svc.store.topic(tid)["revisit_at"] <= day(4)


async def test_change_evaluator_outage_does_not_cancel_original_followup(app):
    start, clock, io, model = app
    svc = start()
    first = participant(svc, "u1", 11)
    tid = first.schedule("meeting", "u1", "Встреча", "Итог", day(2), day(4))["id"]
    second = participant(svc, "u2", 22)
    second.record("current.md", "result", "Встреча состоялась", ["u2"], "reported", "owner", None)

    async def unavailable(*args):
        raise TimeoutError()

    model.review_change = unavailable
    for _ in range(3):
        assert await svc.process()
        clock[0] += 60
    assert svc.store.topic(tid)["status"] == "active"
    assert svc.store.topic(tid)["revisit_at"] == day(2)
    assert not await svc.process()

    async def regular_review(ctx):
        assert ctx.memory_changes[0]["text"] == "Встреча состоялась"
        return {"message": None, "evidence_ids": []}

    model.run = regular_review
    clock[0] = day(2)
    await svc.review(tid)
    assert svc.store.topic(tid)["outcome"] == "silent"


async def test_new_input_during_memory_review_wins(app):
    start, clock, io, model = app
    svc = start()
    first = participant(svc, "u1", 11)
    tid = first.schedule("meeting", "u1", "Встреча", "Итог", day(2), day(4))["id"]
    second = participant(svc, "u2", 22)
    second.record("current.md", "result", "Встреча состоялась", ["u2"], "reported", "owner", None)

    async def concurrent_input(*args):
        svc.accept(
            {
                "update_id": 9,
                "message": {
                    "chat": {"type": "private", "id": 22},
                    "from": {"id": 22},
                    "message_id": 9,
                    "text": "Это была другая встреча",
                },
            }
        )
        return {"action": "close", "revisit_at": None}

    model.review_change = concurrent_input
    await svc.process()
    assert svc.store.topic(tid)["status"] == "active" and not io.sent


async def test_series_survives_one_failed_edition(app):
    start, clock, io, model = app
    svc = start()
    first = participant(svc, "u1", 11, True)
    tid = first.repeat("weekly", "u1", "Неделя", "Итоги", "0 18 * * sun")["id"]

    async def unavailable(ctx):
        raise TimeoutError()

    model.run = unavailable
    for _ in range(3):
        clock[0] = svc.store.topic(tid)["revisit_at"]
        await svc.review(tid)
    assert not io.sent and svc.store.topic(tid)["revisit_at"] == day(8)


async def test_multiple_changes_include_latest_correction_and_participant(app):
    start, clock, io, model = app
    svc = start()
    first = participant(svc, "u1", 11)
    tid = first.schedule("meeting", "u1", "Встреча", "Итог", day(2), day(4))["id"]
    second = participant(svc, "u2", 22)
    for i in range(9):
        second.record(
            "episodes/meeting.md", f"result{i}", f"Поправка {i}", ["u2"], "reported", "owner", None
        )

    async def classify(topic, changes, *args):
        assert topic["source"]["sender_id"] == topic["chat_id"] == 11
        assert all(c["author"] == "22" for c in changes)
        return {
            "action": "keep" if any(c["text"] == "Поправка 8" for c in changes) else "close",
            "revisit_at": None,
        }

    model.review_change = classify
    assert await svc.process()
    assert svc.store.topic(tid)["status"] == "active"
    assert not await svc.process()


async def test_elapsed_interval_keeps_phase_after_delay_and_stops_at_end(app):
    start, clock, io, model = app
    svc = start()
    first = participant(svc, "u1", 11, True)
    tid = first.repeat(
        "pair",
        "u1",
        "Дневник",
        "Новые записи",
        None,
        until=datetime.fromtimestamp(day(10), TZ).isoformat(),
        interval_seconds=3 * 86400,
        first_at=datetime.fromtimestamp(day(2), TZ).isoformat(),
    )["id"]
    assert svc.store.topic(tid)["revisit_at"] == day(2)
    clock[0] = day(6)
    await svc.review(tid)
    assert not io.sent and svc.store.topic(tid)["revisit_at"] == day(8)
    clock[0] = day(8)
    await svc.review(tid)
    assert svc.store.topic(tid)["status"] == "closed"


async def test_forgetting_unrelated_news_keeps_rescheduled_topic(app):
    start, clock, io, model = app
    svc = start()

    def archive(uid, chat):
        svc.accept(
            {
                "update_id": uid,
                "message": {
                    "message_id": uid,
                    "chat": {"type": "private", "id": chat},
                    "from": {"id": chat},
                    "text": "данные",
                },
            }
        )
        with svc.store.db:
            svc.store.db.execute("UPDATE inbox SET status='done' WHERE id=?", (uid,))
        return participant(svc, f"u{uid}", chat)

    first = archive(1, 11)
    tid = first.schedule("meeting", "u1", "Встреча", "Итог", day(2), day(4))["id"]
    second = archive(2, 22)
    second.record("current.md", "meeting", "Встреча состоялась", ["u2"], "reported", "owner", None)
    other = archive(3, 22)
    other.record("current.md", "weather", "Потеплело", ["u3"], "reported", "owner", None)
    model.decision = {
        "action": "revisit",
        "revisit_at": datetime.fromtimestamp(day(1, 12), TZ).isoformat(),
        "relevant_sources": ["u2"],
    }
    assert await svc.process()
    assert svc.store.topic(tid)["revisit_at"] == day(1, 12)
    svc.store.forget(["u3"])
    assert svc.store.topic(tid)["status"] == "active"
    svc.store.forget(["u2"])
    assert svc.store.topic(tid) is None
