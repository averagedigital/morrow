from morrow.agent import Agent
from morrow.config import Settings
from morrow.service import Context, Service
from morrow.store import Store


async def test_default_chat_has_no_release_permissions(tmp_path, monkeypatch):
    cfg = Settings(telegram_owner_id=27, telegram_bot_token="fixture")
    svc = Service(cfg, Store(tmp_path), None, Agent(cfg))

    async def turn(prompt, tools):
        names = {t.name for t in tools}
        assert {"diagnostics", "send_update", "web_search"} <= names
        assert not {"start_development", "edit_code", "apply_code"} & names
        return "ok"

    monkeypatch.setattr("morrow.lab.turn", turn)
    src = dict(id="u1", sender_id=27, text="hello", direct_command=True, metadata={}, extraction="")
    assert (await svc.invoke(Context(svc, "interactive", [src]))).message == "ok"


async def test_editable_workspace_and_proactive_tools(tmp_path, monkeypatch):
    cfg = Settings(telegram_owner_id=27, telegram_bot_token="fixture", self_edit=True)
    svc = Service(cfg, Store(tmp_path), None, Agent(cfg))

    async def turn(prompt, tools):
        names = {t.name for t in tools}
        assert {"apply_code", "edit_code", "delegate", "followup_upsert", "followup_list"} <= names
        return "ok"

    monkeypatch.setattr("morrow.lab.turn", turn)
    src = dict(id="u2", sender_id=27, text="hello", direct_command=True, metadata={}, extraction="")
    assert (await svc.invoke(Context(svc, "interactive", [src]))).message == "ok"


async def test_orchestrator_assigns_scope_instead_of_forwarding_confirmation(tmp_path, monkeypatch):
    from test_service import Telegram, envelope

    from morrow.intent import Intent

    cfg = Settings(telegram_owner_id=27, telegram_bot_token="fixture", self_edit=True)
    svc = Service(cfg, Store(tmp_path), Telegram(), Agent(cfg))

    async def classify(*args):
        return Intent.plain("develop")

    async def turn(prompt, tools):
        assert "original proposal" in prompt
        assert "earlier constraint" in prompt
        worker = next(t for t in tools if t.name == "start_development")
        return await worker.ainvoke({"task": "Implement the agreed calendar filter"})

    monkeypatch.setattr(svc.agent, "intent", classify)
    monkeypatch.setattr("morrow.lab.turn", turn)
    with svc.store.db:
        svc.queue("proposal", "original proposal", [], chat_id=27)
        svc.store.db.execute("UPDATE outbox SET status='sent',telegram_id=9")
        for text in ["earlier constraint", "a", "b", "c"]:
            svc.store.db.execute(
                "INSERT INTO messages(chat_id,role,text) VALUES(27,'owner',?)", (text,)
            )
    update = envelope(10, "go ahead")
    update["message"]["reply_to_message"] = {"message_id": 9}
    svc.accept(update)
    await svc.process()
    assert (tmp_path / "jobs/u10.job").read_text() == "/dev Implement the agreed calendar filter"


async def test_parallel_question_cannot_release_another_turns_draft(tmp_path, monkeypatch):
    cfg = Settings(telegram_owner_id=27, telegram_bot_token="fixture", self_edit=True)
    svc = Service(cfg, Store(tmp_path), None, Agent(cfg))

    async def turn(prompt, tools):
        available = {t.name: t for t in tools}
        assert {"diagnostics", "web_search", "read_code"} <= available.keys()
        assert not {"start_development", "edit_code", "apply_code"} & available.keys()
        result = await available["delegate"].ainvoke({"role": "developer", "task": "change draft"})
        assert "disabled" in result.lower()
        return "ok"

    monkeypatch.setattr("morrow.lab.turn", turn)
    src = dict(
        id="u3", sender_id=27, text="status", direct_command=True, metadata={}, extraction=""
    )
    ctx = Context(svc, "interactive", [src])
    ctx.concurrent = True
    assert (await svc.invoke(ctx)).message == "ok"


async def test_active_background_job_reserves_the_draft(tmp_path, monkeypatch):
    cfg = Settings(telegram_owner_id=27, telegram_bot_token="fixture", self_edit=True)
    svc = Service(cfg, Store(tmp_path), None, Agent(cfg))
    (tmp_path / "jobs").mkdir(exist_ok=True)
    (tmp_path / "jobs/u1.ready").write_text("/dev change")

    async def turn(prompt, tools):
        names = {t.name for t in tools}
        assert {"development_status", "read_code"} <= names
        assert not {"start_development", "edit_code", "apply_code"} & names
        return "busy"

    monkeypatch.setattr("morrow.lab.turn", turn)
    src = dict(
        id="u2", sender_id=27, text="status", direct_command=True, metadata={}, extraction=""
    )
    assert (await svc.invoke(Context(svc, "interactive", [src]))).message == "busy"


async def test_background_developer_checks_runtime_over_socket(tmp_path, monkeypatch):
    import asyncio
    import json
    from pathlib import Path

    from morrow import developer, lab

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lab, "SOCKET_DIR", Path("."))
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    store = Store(tmp_path)
    with store.db:
        store.set("poll_ok", 123)
    (tmp_path / "versions").mkdir(exist_ok=True)
    (tmp_path / "versions/active").write_text('["u14","app"]')
    seen = {}

    async def request(operation, callback, task):
        for name in ("tools", "diagnostics", "development_status"):
            reader, writer = await asyncio.open_unix_connection(callback)
            writer.write((json.dumps(dict(name=name, args={})) + "\n").encode())
            await writer.drain()
            seen[name] = json.loads(await reader.readline())["result"]
            writer.close()
            await writer.wait_closed()
        return "checked"

    monkeypatch.setattr(lab, "request", request)
    await developer.develop("inspect", root=tmp_path)
    assert json.loads(seen["diagnostics"])["last_poll"] == "123"
    assert json.loads(seen["development_status"])["active"] == "u14"
    assert "apply_code" not in seen["tools"]


async def test_delegated_developer_has_diagnostics_without_release_tools(tmp_path, monkeypatch):
    from morrow.store import pack

    cfg = Settings(telegram_owner_id=27, telegram_bot_token="fixture", self_edit=True)
    svc = Service(cfg, Store(tmp_path), None, Agent(cfg))
    src = dict(
        id="u5", sender_id=27, text="inspect", direct_command=True, metadata={}, extraction=""
    )
    svc.store.db.execute("insert into sources values('u5',?,NULL)", (pack(src),))

    async def owner(prompt, tools):
        delegate = next(t for t in tools if t.name == "delegate")
        return await delegate.ainvoke({"role": "developer", "task": "check version"})

    async def worker(prompt, tools):
        names = {t.name for t in tools}
        assert {"diagnostics", "development_status", "edit_code"} <= names
        assert "apply_code" not in names
        return "checked"

    monkeypatch.setattr("morrow.lab.turn", owner)
    monkeypatch.setattr("morrow.agent.turn", worker)
    assert "checked" in (await svc.invoke(Context(svc, "interactive", [src]))).message
