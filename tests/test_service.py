from datetime import datetime, timezone

import pytest
from conftest import FixtureIntent

from morrow.config import Settings
from morrow.service import Service
from morrow.store import Store

NOW = datetime(2026, 11, 24, 10, tzinfo=timezone.utc).timestamp()


def envelope(n, text, forwarded=False):
    msg = {
        "message_id": n,
        "from": {"id": 27},
        "chat": {"id": 27, "type": "private"},
        "date": int(NOW),
        "text": text,
    }
    if forwarded:
        msg["forward_origin"] = {
            "type": "hidden_user",
            "sender_user_name": "name",
            "date": int(NOW) - 60,
        }
    return {"update_id": n, "message": msg}


class Telegram:
    def __init__(self):
        self.sent = []

    async def send(self, text, chat_id):
        self.sent.append(text)
        return len(self.sent)

    async def extract(self, message):
        return "", None


class Scenario(FixtureIntent):
    async def run(self, ctx):
        if ctx.mode == "proactive":
            if self.during:
                self.during()
            return {
                "message": "Шеф, получилось встретиться?",
                "evidence_ids": [ctx.topic["source_id"]],
            }
        if "forget_sources" in ctx.controls:
            await ctx.controls["forget_sources"].ainvoke({})
            return {"message": "Удалила.", "evidence_ids": []}
        src = ctx.sources[0]
        sid = src["id"]
        ctx.record("episodes/meeting.md", "meeting", src["text"], [sid], "reported", "owner", None)
        if src["text"] == "Договорились встретиться":
            ctx.schedule("meeting", sid, "Встреча", "Уточнить результат", NOW + 4000, NOW + 8000)
        else:
            ctx.close(1)
        return {"message": None, "evidence_ids": [sid]}

    during = None


@pytest.fixture
def app(tmp_path):
    cfg = Settings(
        telegram_owner_id=27,
        telegram_bot_token="fake",
        data_dir=tmp_path,
        group_seconds=0,
    )
    clock = [NOW]
    agent = Scenario()
    telegram = Telegram()

    def start():
        return Service(cfg, Store(tmp_path), telegram, agent, lambda: clock[0])

    return start, clock, telegram, agent


@pytest.mark.parametrize("cancel", [False, True])
async def test_meeting_survives_restart(app, cancel):
    start, clock, telegram, _ = app
    service = start()
    update = envelope(100, "Договорились встретиться")
    service.accept(update)
    service.accept(update)
    service.store.close()
    service = start()
    await service.process()
    assert service.store.db.execute("select count(*) from sources").fetchone()[0] == 1
    assert "Договорились" in (service.store.memory / "episodes/meeting.md").read_text()
    service.store.close()
    service = start()
    clock[0] += 4100
    if cancel:
        service.accept(envelope(101, "Отменили"))
        await service.process()
    await service.review(1)
    await service.review(1)
    assert telegram.sent == ([] if cancel else ["Шеф, получилось встретиться?"])
    if not cancel:
        assert service.store.history()[-1]["telegram_id"] == 1
        service.accept(envelope(102, "Да, перенесли"))
        await service.process()
    assert service.store.topic(1)["status"] == "closed"


async def test_input_arrives_while_reviewing(app):
    start, clock, telegram, agent = app
    s = start()
    s.accept(envelope(1, "Договорились встретиться"))
    await s.process()
    clock[0] += 4100
    agent.during = lambda: s.accept(envelope(2, "Отменили"))
    await s.review(1)
    assert telegram.sent == []


async def test_forget_removes_sources_derivatives_history_and_schedule(app):
    start, clock, telegram, _ = app
    s = start()
    s.accept(envelope(42, "Договорились встретиться"))
    await s.process()
    s.accept(envelope(43, "Забудь источник u42"))
    await s.process()
    s.store.close()
    s = start()
    assert not s.store.source("u42")
    assert s.store.topic(1) is None
    assert "Договорились" not in "".join(p.read_text() for p in s.store.memory.rglob("*.md"))
    assert "Договорились" not in str(s.store.history())
    s.accept(envelope(42, "Договорились встретиться"))
    await s.process()
    assert not s.store.source("u42")


async def test_uncertain_delivery_is_never_retried(app):
    start, clock, telegram, _ = app
    s = start()
    s.accept(envelope(1, "Договорились встретиться"))
    await s.process()
    clock[0] += 4100

    async def lost_response(text, chat_id):
        telegram.sent.append(text)
        raise TimeoutError()

    telegram.send = lost_response
    await s.review(1)
    s.store.close()
    await start().review(1)
    assert len(telegram.sent) == 1
    assert start().store.db.execute("select status from outbox").fetchone()[0] == "unknown"


async def test_forget_erases_edit_quoted_copy_and_derived_topic(app):
    from morrow.service import Context

    start, clock, _, _ = app
    s = start()
    first = envelope(11, "Договорились встретиться")
    s.accept(first)
    await s.process()
    second = envelope(12, "Уточнение")
    second["message"]["reply_to_message"] = first["message"]
    second["message"]["quote"] = {"text": first["message"]["text"]}
    s.accept(second)
    src = await s.archive(s.pending_group()[0])
    ctx = Context(s, "interactive", [src])
    ctx.schedule("meeting", "u12", "Встреча", "узнать", clock[0] + 100, clock[0] + 900)
    s.store.forget(["u11"])
    assert s.store.topic(1) is None
    assert "Договорились" not in str(s.store.source("u12"))
    assert "Договорились" not in str(
        s.store.db.execute("SELECT payload FROM inbox WHERE id=12").fetchone()[0]
    )
    edit = envelope(13, "Договорились встретиться")
    edit["edited_message"] = edit.pop("message")
    edit["edited_message"]["message_id"] = 11
    s.accept(edit)
    assert (
        s.store.db.execute(
            "SELECT count(*) FROM inbox WHERE id=13 AND payload IS NOT NULL"
        ).fetchone()[0]
        == 0
    )


async def test_caption_opt_out_precedes_media_and_archive(app):
    start, _, _, _ = app
    s = start()

    async def forbidden(m):
        pytest.fail("opt-out reached media provider")

    s.io.extract = forbidden
    u = envelope(88, "")
    u["message"].update(caption="не сохраняй", photo=[{"file_id": "sensitive"}])
    s.accept(u)
    await s.process()
    assert not s.store.source("u88")
    assert s.store.db.execute("SELECT payload FROM inbox WHERE id=88").fetchone()[0] is None


async def test_restart_of_prepared_proactive_outbox_requires_fresh_review(app):
    start, clock, tg, _ = app
    s = start()
    s.accept(envelope(1, "Договорились встретиться"))
    await s.process()
    clock[0] += 4100
    with s.store.db:
        s.queue("old", "устаревший текст", ["u1"], 1)
    s.store.close()
    s = start()
    await s.drain()
    assert tg.sent == []
    await s.review(1)
    assert tg.sent == ["Шеф, получилось встретиться?"]


async def test_postponed_event_can_resume_waiting_topic(app):
    from morrow.service import Context

    start, clock, tg, _ = app
    s = start()
    s.accept(envelope(1, "Договорились встретиться"))
    await s.process()
    clock[0] += 4100
    await s.review(1)
    s.accept(envelope(2, "Перенесли на завтра"))
    src = await s.archive(s.pending_group()[0])
    ctx = Context(s, "interactive", [src])
    result = ctx.schedule(
        "meeting",
        "u2",
        "Перенесённая встреча",
        "Узнать результат",
        clock[0] + 86000,
        clock[0] + 170000,
    )
    assert result["id"] == 1
    assert s.store.topic(1)["status"] == "active"
    assert s.store.topic(1)["sends"] == 1


async def test_temporary_review_error_rescheduled(app):
    start, clock, tg, agent = app
    s = start()
    s.accept(envelope(1, "Договорились встретиться"))
    await s.process()
    clock[0] += 4100
    original = agent.run

    async def timeout(ctx):
        raise TimeoutError()

    agent.run = timeout
    await s.review(1)
    retry = s.store.topic(1)
    assert retry["status"] == "active" and retry["revisit_at"] > clock[0]
    clock[0] = retry["revisit_at"]
    agent.run = original
    await s.review(1)
    assert len(tg.sent) == 1


@pytest.mark.parametrize("number", [1, 2])
async def test_optout_applies_to_album_even_when_caption_arrives_second(app, number):
    start, _, tg, _ = app
    s = start()

    async def forbidden(m):
        pytest.fail("excluded album reached vision")

    tg.extract = forbidden
    for i in (1, 2):
        u = envelope(i, "")
        u["message"].update(
            photo=[{"file_id": "private"}],
            media_group_id="album",
            caption="не сохраняй" if number == i else "",
        )
        s.accept(u)
    await s.process()
    await s.process()
    late = envelope(3, "")
    late["message"].update(photo=[{"file_id": "late"}], media_group_id="album")
    s.accept(late)
    await s.process()
    assert not s.store.db.execute("select 1 from sources").fetchone()


async def test_history_does_not_offer_unread_dependencies_as_citations(app):
    from morrow.service import Context

    start, _, _, _ = app
    svc = start()
    svc.accept(envelope(10, "Договорились встретиться"))
    await svc.process()
    svc.queue("card", "Напоминание", ["note1", "u10"], chat_id=27)
    await svc.drain()
    ctx = Context(svc, "interactive", [{"sender_id": 27, "id": "u11"}])
    assert ctx.history[-1] == {"role": "assistant", "text": "Напоминание"}
    assert ctx.history[0]["text"] == "Договорились встретиться"
    with pytest.raises(ValueError, match="read cited sources first"):
        ctx.validate_ids(["u10"])
    assert ctx.read("u10")["text"] == "Договорились встретиться"
    ctx.validate_ids(["u10"])
