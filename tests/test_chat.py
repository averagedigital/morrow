from types import SimpleNamespace
from unittest.mock import AsyncMock

from conftest import FixtureIntent
from test_service import envelope

from morrow.chat import chat_tools
from morrow.config import Settings
from morrow.service import Context, Service
from morrow.store import Store
from morrow.transport import Transport


class Model(FixtureIntent):
    async def run(self, ctx):
        self.ctx = ctx
        self.tools = {tool.name: tool.ainvoke for tool in chat_tools(ctx)}
        return await self.respond(ctx)


async def test_chat_controls(tmp_path):
    cfg = Settings(
        telegram_owner_id=27,
        telegram_second_owner_id=28,
        telegram_bot_token="test",
        stickers={"Кот": "test"},
    )
    bot = AsyncMock()
    bot.send_rich_message.return_value = SimpleNamespace(message_id=100)
    bot.send_animation.return_value = SimpleNamespace(message_id=101)
    model = Model()
    io = Transport(cfg, bot, None)
    svc = Service(cfg, Store(tmp_path), io, model)
    svc.ui = io

    async def respond(ctx):
        reply = model.tools["reply_to_message"]
        assert "error" in await reply({"message_id": 1, "quote": "нет"})
        assert "prepared" in await reply({"message_id": 1, "quote": "да"})
        return {"message": "ответ", "evidence_ids": []}

    model.respond = respond
    svc.accept(envelope(1, "давай"))
    await svc.process()
    params = bot.send_rich_message.call_args.kwargs["reply_parameters"]
    assert (params.message_id, params.quote) == (1, "да")
    event = {
        "chat": {"type": "private", "id": 27},
        "message_id": 100,
        "user": {"id": 27},
        "date": 1,
        "new_reaction": [{"type": "emoji", "emoji": "🔥"}],
    }
    svc.accept({"update_id": 2, "message_reaction": dict(event, user={"id": 28})})
    assert "owner_reactions" not in model.ctx.recent_messages()[-1]
    svc.accept({"update_id": 3, "message_reaction": event})
    assert model.ctx.recent_messages()[-1]["owner_reactions"] == ["🔥"]
    svc.accept({"update_id": 4, "message_reaction": dict(event, new_reaction=[])})
    svc.accept({"update_id": 3, "message_reaction": event})
    assert model.ctx.recent_messages()[-1]["owner_reactions"] == []

    async def edit(ctx):
        change = model.tools["edit_my_message"]
        assert "error" in await change({"message_id": 1, "text": "нет"})
        assert "edited" in await change({"message_id": 100, "text": "исправлено"})
        return {"message": None, "evidence_ids": []}

    model.respond = edit
    svc.accept(envelope(5, "исправь"))
    await svc.process()
    bot.edit_message_text.assert_awaited_once()
    assert svc.store.history(27)[1]["text"] == "исправлено"
    assert svc.store.db.execute("SELECT text FROM outbox").fetchone()[0] == "исправлено"

    async def gif(ctx):
        results = await model.tools["search_chat_media"]({"query": "кот"})
        assert results["stickers"] == [{"alias": "Кот"}]
        assert results["gifs"][0]["id"] == "u6"
        await model.tools["choose_gif"]({"source_id": "u6"})
        return {"message": None, "evidence_ids": []}

    model.respond = gif
    update = envelope(6, "")
    update["message"].update(
        animation={"file_id": "file", "file_name": "КОТ.gif"},
        document={"file_id": "file"},
    )
    svc.accept(update)
    await svc.process()
    bot.send_animation.assert_awaited_once_with(chat_id=27, animation="file")
    other = Context(svc, "interactive", [{"id": "u7", "sender_id": 28}])
    tools = {t.name: t.ainvoke for t in chat_tools(other)}
    assert not (await tools["search_chat_media"]({}))["gifs"]
    assert "error" in await tools["choose_gif"]({"source_id": "u6"})
    assert "error" in await tools["reply_to_message"]({"message_id": 100})
    svc.store.forget(["u1"])
    assert not svc.store.db.execute("SELECT 1 FROM owner_feedback").fetchone()
    svc.store.close()


async def test_freehand_bubbles_and_silent_reaction(tmp_path, monkeypatch):
    from morrow.agent import Agent

    cfg = Settings(telegram_owner_id=27, telegram_bot_token="test")
    svc = Service(cfg, Store(tmp_path), AsyncMock(), Agent(cfg))
    src = dict(
        id="u1",
        sender_id=27,
        text="привет",
        direct_command=True,
        metadata={},
        extraction="",
    )

    async def turn(prompt, tools):
        assert "[bubble]" in prompt
        return "привет\n[bubble]\nкак дела?"

    monkeypatch.setattr("morrow.lab.turn", turn)
    reply = await svc.invoke(Context(svc, "interactive", [src]))
    assert (reply.message, reply.following_messages) == ("привет", ["как дела?"])

    async def react(prompt, tools):
        await next(t for t in tools if t.name == "react_to_message").ainvoke({"emoji": "🔥"})
        return "[silent]"

    monkeypatch.setattr("morrow.lab.turn", react)
    ctx = Context(svc, "interactive", [src])
    assert (await svc.invoke(ctx)).message is None
    assert ctx.reaction == "🔥"
    svc.store.close()
