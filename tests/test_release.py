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
