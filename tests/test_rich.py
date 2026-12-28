from morrow.rich import render, stage_draft


def test_rich_response_escapes_raw_input_and_collapses_sources():
    doc = render(
        "## Наш ноябрь\n\n**Поездка** в субботу.\n\n<tg-button>unsafe</tg-button>",
        [{"id": "u2", "text": "<img src=x>", "source_message_at": 1700000000}],
    )
    assert "<h2>Наш ноябрь</h2>" in doc.html and "<b>Поездка</b>" in doc.html
    assert "<details>" in doc.html and "&lt;img" in doc.html and "<tg-time" in doc.html
    assert "<tg-button>" not in doc.html
    assert "<tg-thinking>" in stage_draft("Распознаю голосовое").html


async def test_reaction_is_delivered_after_commit_without_chat_message(tmp_path):
    from types import SimpleNamespace

    from conftest import FixtureIntent

    from morrow.config import Settings
    from morrow.intent import Intent
    from morrow.service import Service
    from morrow.store import Store
    from morrow.transport import Transport

    calls = []

    class Bot:
        async def send_rich_message_draft(self, **args):
            calls.append(("draft", args["chat_id"], args["draft_id"]))

        async def set_message_reaction(self, **args):
            assert "воспоминание" in store.path("current.md").read_text()
            calls.append(("reaction", args["chat_id"], args["message_id"]))

        async def send_rich_message(self, **args):
            calls.append(("rich", args["chat_id"], args["rich_message"].html))
            return SimpleNamespace(message_id=99)

    class Model(FixtureIntent):
        async def intent(self, *args):
            return Intent.plain("store")

        async def run(self, ctx):
            ctx.record("current.md", "moment", "воспоминание", ["u11"], "reported", "owner", None)
            ctx.reaction = "❤"
            return {"message": None, "evidence_ids": ["u11"]}

    cfg = Settings(
        telegram_owner_id=1,
        telegram_bot_token="dummy",
    )
    store = Store(tmp_path)
    transport = Transport(cfg, Bot(), None)
    s = Service(cfg, store, transport, Model())
    s.ui = transport
    s.accept(
        {
            "update_id": 11,
            "message": {
                "message_id": 8,
                "date": 1,
                "text": "добавь в нашу историю",
                "from": {"id": 1},
                "chat": {"type": "private", "id": 1},
            },
        }
    )
    await s.process()
    assert [c for c in calls if c[0] != "draft"] == [("reaction", 1, 8)]
    assert not store.db.execute("select 1 from outbox").fetchone()


async def test_native_gallery_does_not_interpret_model_html(tmp_path):
    from types import SimpleNamespace

    from morrow.config import Settings
    from morrow.store import Store, pack
    from morrow.transport import Transport

    docs = []

    class Bot:
        async def send_rich_message(self, **kwargs):
            docs.append(kwargs)
            return SimpleNamespace(message_id=88)

    cfg = Settings(
        telegram_owner_id=1,
        telegram_bot_token="dummy",
    )
    io = Transport(cfg, Bot(), None)
    store = Store(tmp_path)
    for i in [1, 2]:
        with store.db:
            store.db.execute(
                "insert into inbox(id,received,payload) values(?,?,?)",
                (i, 1, pack({"message": {"photo": [{"file_id": f"photo-{i}"}]}})),
            )
            store.db.execute(
                "insert into sources values(?,?,null)", (f"u{i}", pack({"id": f"u{i}"}))
            )
    assert (
        await io.deliver(
            "## Альбом", 1, [], {"photos": ["u1", "u2"], "gallery": "slideshow"}, store
        )
        == 88
    )
    doc = docs[0]["rich_message"]
    assert "<tg-slideshow>" in doc.html and [m.media.media for m in doc.media] == [
        "photo-1",
        "photo-2",
    ]
    assert "reply_markup" not in docs[0]


async def test_failed_reaction_does_not_block_other_deliveries(tmp_path):
    from morrow.config import Settings
    from morrow.service import Service
    from morrow.store import Store

    cfg = Settings(
        telegram_owner_id=1,
        telegram_bot_token="dummy",
    )
    store = Store(tmp_path)
    delivered = []

    class UI:
        async def react(self, *args):
            raise TimeoutError()

        async def deliver(self, *args):
            delivered.append(args[0])
            return 7

    s = Service(cfg, store, None, None)
    s.ui = UI()
    with store.db:
        store.db.execute("insert into reactions(event,chat,mid,emoji) values(1,1,99,'❤')")
        s.queue("test", "ответ", [], chat_id=1)
    await s.drain()
    assert delivered == ["ответ"]
    assert store.db.execute("select attempts from reactions").fetchone()[0] == 1


def test_source_notes_identify_original_material_without_internal_ids():
    html = render(
        "Ответ",
        [
            {
                "id": "private-ref",
                "text": "<привет>",
                "forwarded": True,
                "name": "Переслал",
                "origin": {"sender_user_name": "Автор"},
            },
            {"id": "photo-ref", "file": ["image/jpeg", "x.jpg"], "extraction": "Два дерева"},
        ],
    ).html
    assert "Автор" in html and "&lt;привет&gt;" in html and "Два дерева" in html
    assert "Фото" in html and "Переслал" not in html
    assert "private-ref" not in html and "photo-ref" not in html
    assert "<blockquote expandable>" not in html


async def test_current_question_is_not_a_visible_source(tmp_path):
    import json

    from test_service import Scenario, Telegram, envelope

    from morrow.config import Settings
    from morrow.service import Service
    from morrow.store import Store

    class Answer(Scenario):
        async def run(self, ctx):
            if ctx.sources[0]["id"] == "u1":
                return {"message": None, "evidence_ids": []}
            ctx.read("u1")
            return {"message": "Вижу.", "evidence_ids": ["u1", "u2"]}

    cfg = Settings(
        telegram_owner_id=27,
        telegram_bot_token="dummy",
        group_seconds=0,
    )
    svc = Service(cfg, Store(tmp_path), Telegram(), Answer())
    svc.accept(envelope(1, "Старая цитата", forwarded=True))
    await svc.process()
    svc.accept(envelope(2, "Что видно?"))
    await svc.process()
    row = svc.store.db.execute("select presentation,refs from outbox where id='in:2:0'").fetchone()
    assert json.loads(row["presentation"])["evidence"] == ["u1"]
    assert "u2" in json.loads(row["refs"])


async def test_explicit_reaction_has_no_draft_or_text(tmp_path):
    from conftest import FixtureIntent
    from test_service import envelope

    from morrow.config import Settings
    from morrow.service import Service
    from morrow.store import Store
    from morrow.transport import Transport

    calls = []

    class Bot:
        async def send_rich_message_draft(self, **kwargs):
            calls.append("draft")

        async def set_message_reaction(self, **kwargs):
            calls.append(kwargs["reaction"][0].emoji)

    class Model(FixtureIntent):
        async def run(self, ctx):
            ctx.reaction = "❤"
            return {"message": None, "evidence_ids": []}

    cfg = Settings(
        telegram_owner_id=27,
        telegram_bot_token="dummy",
    )
    ui = Transport(cfg, Bot(), None)
    svc = Service(cfg, Store(tmp_path), ui, Model())
    svc.ui = ui
    svc.accept(envelope(3, "Отреагируй"))
    await svc.process()
    assert calls == ["❤"]


async def test_model_reply_bubbles_and_selected_sticker_are_delivered_once(tmp_path):
    from types import SimpleNamespace

    from conftest import FixtureIntent
    from test_service import envelope

    from morrow.config import Settings
    from morrow.service import Service
    from morrow.store import Store
    from morrow.transport import Transport

    calls = []

    class Bot:
        async def send_rich_message_draft(self, **args):
            pass

        async def send_rich_message(self, **args):
            calls.append(args["rich_message"].html)
            return SimpleNamespace(message_id=len(calls))

        async def send_sticker(self, **args):
            calls.append((args["chat_id"], args["sticker"]))
            return SimpleNamespace(message_id=len(calls))

    class Model(FixtureIntent):
        async def run(self, ctx):
            ctx.sticker = "обнять"
            return {
                "message": "Первая",
                "following_messages": ["А ещё одна мысль."],
                "evidence_ids": [],
            }

    cfg = Settings(
        telegram_owner_id=27,
        telegram_bot_token="dummy",
        stickers={"обнять": "file_1"},
    )
    transport = Transport(cfg, Bot(), None)
    svc = Service(cfg, Store(tmp_path), transport, Model())
    svc.ui = transport
    svc.accept(envelope(4, "Как дела?"))
    await svc.process()
    await svc.process()
    assert calls == ["<p>Первая</p>", "<p>А ещё одна мысль.</p>", (27, "file_1")]
    assert [r[0] for r in svc.store.db.execute("select status from outbox")] == ["sent"] * 3
    svc.store.forget(["u4"])
    assert not svc.store.history(27)


async def test_failed_first_bubble_does_not_send_its_continuation(tmp_path):
    from test_service import Telegram

    from morrow.config import Settings
    from morrow.service import Service
    from morrow.store import Store

    class Broken(Telegram):
        async def send(self, text, chat_id):
            self.sent.append(text)
            raise TimeoutError()

    cfg = Settings(
        telegram_owner_id=27,
        telegram_bot_token="dummy",
    )
    io = Broken()
    svc = Service(cfg, Store(tmp_path), io, None)
    with svc.store.db:
        svc.queue("group", "Первое", [], chat_id=27, following=["Второе"])
    await svc.drain()
    assert io.sent == ["Первое"]
    assert [r[0] for r in svc.store.db.execute("select status from outbox order by rowid")] == [
        "unknown",
        "failed",
    ]


async def test_voice_action_precedes_synthesis_and_effect_is_forwarded():
    from types import SimpleNamespace

    from morrow.config import Settings
    from morrow.transport import Transport

    cfg = Settings(
        telegram_owner_id=27,
        telegram_bot_token="fixture",
    )
    events = []

    class Bot:
        async def send_chat_action(self, **kw):
            events.append(kw["action"])

        async def send_voice(self, **kw):
            events.append(kw["message_effect_id"])
            return SimpleNamespace(message_id=5)

    class Speech:
        async def synthesize(self, text):
            events.append("synthesis")
            return b"voice"

    io = Transport(cfg, Bot(), Speech())
    await io.deliver("Ура", 27, [], {"voice": True, "effect": "heart"}, None)
    assert events == ["record_voice", "synthesis", "5159385139981059251"]


async def test_text_effect_is_optional_and_accepts_legacy_layout():
    from types import SimpleNamespace

    from morrow.config import Settings
    from morrow.transport import Transport

    cfg = Settings(
        telegram_owner_id=27,
        telegram_bot_token="fixture",
        celebration_effect_id="123",
    )
    effects = []

    class Bot:
        async def send_rich_message(self, **options):
            effects.append(options.get("message_effect_id"))
            return SimpleNamespace(message_id=42)

    io = Transport(cfg, Bot(), None)
    for layout in ({}, {"effect": "party"}, {"effect": "fire"}, {"celebration": True}):
        await io.deliver("Готово", 27, [], layout, None)
    assert effects == [None, "5046509860389126442", "5104841245755180586", "123"]


async def test_selected_sticker_shows_native_action_in_active_chat(tmp_path):
    from types import SimpleNamespace

    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from test_agent import Probe
    from test_service import envelope

    from morrow.agent import Agent
    from morrow.config import Settings
    from morrow.intent import Intent
    from morrow.service import Service
    from morrow.store import Store
    from morrow.transport import Transport

    class Model(Probe):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if self.calls:
                return super()._generate(messages, **kwargs)
            self.calls.append(messages)
            msg = AIMessage(
                content="",
                tool_calls=[{"name": "choose_sticker", "args": {"alias": "cat"}, "id": "pick"}],
            )
            return ChatResult(generations=[ChatGeneration(message=msg)])

    class StickerAgent(Agent):
        async def intent(self, *args):
            return Intent.plain("talk")

    cfg = Settings(
        telegram_owner_id=27,
        telegram_bot_token="fixture",
        stickers={"cat": "sticker_id"},
    )
    events = []

    class Bot:
        async def send_chat_action(self, **options):
            events.append((options["chat_id"], options["action"]))

        async def send_sticker(self, chat_id, sticker):
            events.append((chat_id, sticker))
            return SimpleNamespace(message_id=1)

    ui = Transport(cfg, Bot(), None)
    svc = Service(cfg, Store(tmp_path), ui, StickerAgent(cfg, Model()))
    svc.ui = ui
    svc.accept(envelope(7, "Пришли кота"))
    await svc.process()
    assert events == [(27, "choose_sticker"), (27, "sticker_id")]
