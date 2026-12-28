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
