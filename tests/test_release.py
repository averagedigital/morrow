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
