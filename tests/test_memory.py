from types import SimpleNamespace

import pytest

from morrow.agent import Agent
from morrow.config import Settings
from morrow.service import Context, Service
from morrow.store import Store, pack


@pytest.fixture
def svc(tmp_path):
    cfg = Settings(telegram_owner_id=27, telegram_bot_token="fake", data_dir=tmp_path)
    service = Service(cfg, Store(tmp_path), None, Agent(cfg))
    db = service.store.db
    with db:
        db.executemany(
            "insert into messages(chat_id,role,text,telegram_id) values(27,'owner',?,?)",
            [(f"sample-{n:02}", n) for n in range(24)],
        )
        db.execute("insert into messages(chat_id,role,text) values(91,'owner','foreign')")
        service.queue("key", "original proposal", [], chat_id=27)
        db.execute("update outbox set status='sent', telegram_id=45")
        db.execute("""insert into followups(key,chat_id,subject,hint,source_id,origin,expires_at)
                      values('a',27,'active topic','','u1','explicit',9999999999)""")
        db.execute(
            "insert into sources values('u1',?,NULL)",
            (
                pack(
                    dict(
                        id="u1",
                        sender_id=27,
                        text="go ahead",
                        direct_command=True,
                        metadata={"reply_to_message": {"message_id": 45}},
                        extraction="",
                    )
                ),
            ),
        )
    return service


async def test_owner_context_is_bounded(svc, monkeypatch):
    async def turn(prompt, tools):
        assert "original proposal" in prompt
        assert "sample-04" in prompt and "sample-03" not in prompt
        assert "foreign" not in prompt
        assert "active topic" in prompt and "previous decisions" in prompt
        return "ok"

    svc.store.set("brief:27", pack({"through": 4, "text": "previous decisions"}))
    monkeypatch.setattr("morrow.lab.turn", turn)
    await svc.invoke(Context(svc, "interactive", [svc.store.source("u1")]))


async def test_summary_is_scoped_and_invalidated(svc):
    from morrow.brief import refresh

    async def summarize(prompt):
        assert "sample-03" in prompt and "sample-04" not in prompt and "foreign" not in prompt
        return SimpleNamespace(content="short summary")

    svc.agent.model = SimpleNamespace(ainvoke=summarize)
    await refresh(svc)
    assert "short summary" in svc.store.value("brief:27")
    svc.store.db.execute("update messages set text='edited' where telegram_id=1")
    assert svc.store.value("brief:27") is None
    await refresh(svc)
    svc.store.db.execute("delete from messages where telegram_id=1")
    assert svc.store.value("brief:27") is None


async def test_terminal_archive_lifetime(svc, tmp_path, monkeypatch):
    import asyncio
    import json
    from pathlib import Path

    from morrow import lab

    paths = []

    async def request(operation, callback, task):
        reader, writer = await asyncio.open_unix_connection(callback)
        writer.write(b'{"name":"history_md","args":{}}\n')
        await writer.drain()
        path = Path(json.loads(await reader.readline())["result"])
        paths.append(path)
        assert path.suffix == ".md" and "sample-00" in path.read_text()
        assert "foreign" not in path.read_text() and "sample-04" not in path.read_text()
        writer.close()
        await writer.wait_closed()
        return "ok"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lab, "SOCKET_DIR", Path("."))
    monkeypatch.setattr(lab, "request", request)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    await svc.invoke(Context(svc, "interactive", [svc.store.source("u1")]))
    assert paths and not paths[0].exists()


async def test_release_result_is_reviewed_once(svc, tmp_path):
    from morrow.jobs import results

    async def review(messages):
        data = messages[-1][1]
        assert "raw report" in data and "original proposal" in data
        assert "calendar filter" in data and '"active":"u1"' in data
        return SimpleNamespace(content="reviewed result")

    svc.agent.model = SimpleNamespace(ainvoke=review)
    for folder in ("results", "versions", "jobs"):
        (tmp_path / folder).mkdir(exist_ok=True)
    (tmp_path / "versions/active").write_text('["u1","app"]')
    (tmp_path / "jobs/u1.ready").write_text("/dev calendar filter")
    (tmp_path / "results/u1.done").write_text("raw report")
    await results(svc)
    await results(svc)
    rows = svc.store.db.execute("select text from outbox where status='pending'")
    assert [r[0] for r in rows] == ["reviewed result"]


async def test_no_report_after_source_is_forgotten(svc, tmp_path):
    from morrow.jobs import results

    async def review(messages):
        svc.store.db.execute("delete from sources where id='u1'")
        return SimpleNamespace(content="reviewed result")

    svc.agent.model = SimpleNamespace(ainvoke=review)
    (tmp_path / "results").mkdir(exist_ok=True)
    (tmp_path / "results/u1.done").write_text("raw report")
    await results(svc)
    assert not svc.store.db.execute("select 1 from outbox where status='pending'").fetchone()


async def test_release_does_not_wait_for_reports(svc, tmp_path):
    from morrow.jobs import promote

    (tmp_path / "jobs").mkdir(exist_ok=True)
    job = tmp_path / "jobs/u7.job"
    job.write_text("/apply change")
    svc.store.db.execute("insert into inbox(id,received,status) values(7,1,'done')")
    promote(svc)
    assert job.with_suffix(".ready").read_text() == "/apply change"


async def test_failed_review_is_visible_without_replaying_work(svc, tmp_path):
    from morrow.brief import context
    from morrow.jobs import results

    async def unavailable(messages):
        raise TimeoutError

    svc.agent.model = SimpleNamespace(ainvoke=unavailable)
    (tmp_path / "results").mkdir(exist_ok=True)
    (tmp_path / "results/u1.done").write_text("private output")
    await results(svc)
    assert svc.store.value("received:u1") is None
    assert context(svc.store, 27, "u2")["report_errors"] == ["u1"]
    assert not svc.store.db.execute("select 1 from outbox where status='pending'").fetchone()


async def test_report_distinguishes_pointer_from_running_code(svc, tmp_path):
    import json
    from pathlib import Path

    from morrow import jobs

    observed = []

    async def review(messages):
        observed.append(json.loads(messages[-1][1]))
        return SimpleNamespace(content="reviewed")

    svc.agent.model = SimpleNamespace(ainvoke=review)
    (tmp_path / "versions").mkdir(exist_ok=True)
    (tmp_path / "versions/active").write_text('["u1","app"]')
    (tmp_path / "heartbeat").touch()
    (tmp_path / "results").mkdir(exist_ok=True)
    (tmp_path / "results/u1.done").write_text("worker finished")
    await jobs.results(svc)
    data = observed[0]
    assert data["running"] == Path(jobs.__file__).resolve().parents[1].name
    assert data["active"] == "u1" and data["activation_confirmed"] is False
    assert data["heartbeat_at"] == (tmp_path / "heartbeat").stat().st_mtime


def test_invalid_pointer_cannot_confirm_activation(tmp_path):
    from morrow.jobs import release_state

    (tmp_path / "versions").mkdir()
    for data in ("", "[]", "{}", '[""]', '["u4",42]'):
        (tmp_path / "versions/active").write_text(data)
        state = release_state(tmp_path)
        assert state["active"] is None and state["pointer_error"]


async def test_release_status_flags_links_even_if_target_matches(svc, tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from morrow import jobs

    draft = tmp_path / "draft"
    (draft / "morrow").mkdir(parents=True)
    (draft / "morrow/jobs.py").symlink_to(Path(jobs.__file__))
    monkeypatch.setattr(jobs, "WORK", draft)
    _, status = jobs.runtime_tools(tmp_path, svc.store.db, lambda: "idle")
    assert "morrow/jobs.py" in json.loads(await status.ainvoke({}))["unapplied"]
