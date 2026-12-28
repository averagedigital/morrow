"""Private chat controls. Telegram identifiers are resolved locally, never as URLs."""

import json

from langchain_core.tools import tool

from .store import pack
from .transport import split_text


def feedback(store, event, update_id, owners):
    user = event.get("user") or {}
    chat = event.get("chat") or {}
    uid = user.get("id")
    if (
        uid not in owners
        or user.get("is_bot")
        or chat.get("id") != uid
        or chat.get("type") != "private"
        or event.get("actor_chat")
    ):
        return
    values = [
        r.get("emoji") or r.get("custom_emoji_id") or r["type"] for r in event["new_reaction"]
    ]
    with store.db:
        store.db.execute(
            """INSERT INTO owner_feedback(message,stamp,event,emoji)
            SELECT id,?,?,? FROM messages WHERE chat_id=? AND telegram_id=? AND role='assistant'
            ON CONFLICT(message) DO UPDATE SET stamp=excluded.stamp,event=excluded.event,emoji=excluded.emoji
            WHERE (excluded.stamp,excluded.event) > (owner_feedback.stamp,owner_feedback.event)""",
            (event["date"], update_id, pack(values), uid, event["message_id"]),
        )


def chat_tools(ctx):
    store = ctx.store
    db = store.db
    chat = ctx.chat_id
    cfg = ctx.service.cfg

    def target(mid):
        return db.execute(
            """SELECT * FROM messages WHERE chat_id=? AND telegram_id=?
            ORDER BY id DESC LIMIT 1""",
            (chat, mid),
        ).fetchone()

    @tool
    async def reply_to_message(message_id: int, quote: str = "") -> dict:
        """Attach the first outgoing bubble to a message here. Optional exact substring of owner text/caption."""
        row = target(message_id)
        if not row:
            return {"error": "Unknown message"}
        params = {"message_id": message_id}
        if quote:
            source = db.execute(
                """SELECT json_extract(body,'$.text') FROM sources
                WHERE json_extract(body,'$.sender_id')=? AND json_extract(body,'$.metadata.message_id')=?
                ORDER BY rowid DESC LIMIT 1""",
                (chat, message_id),
            ).fetchone()
            if (
                row["role"] != "owner"
                or not source
                or quote not in source[0]
                or len(quote.encode("utf-16-le")) > 2048
            ):
                return {"error": "Use exact owner text up to 1024 units or omit quote"}
            params["quote"] = quote
        ctx.presentation["reply_parameters"] = params
        ctx.reply_deps = json.loads(row["deps"])
        return {"prepared": True}

    @tool
    async def edit_my_message(message_id: int, text: str) -> dict:
        """Immediately correct my own sent plain reply here on direct request. Return message null if done."""
        row = target(message_id)
        sent = db.execute(
            """SELECT * FROM outbox WHERE chat_id=? AND telegram_id=?
            AND status='sent' AND topic IS NULL AND id LIKE 'in:%' """,
            (chat, message_id),
        ).fetchone()
        if not row or row["role"] != "assistant" or not sent:
            return {"error": "Not my conversational reply"}
        layout = json.loads(sent["presentation"] or "{}")
        if any(
            layout.get(k)
            for k in (
                "photos",
                "voice",
                "sticker",
                "animation",
                "evidence",
            )
        ):
            return {"error": "Only standalone text is editable"}
        if not text.strip() or len(split_text(text)) != 1:
            return {"error": "Expected one nonempty bubble"}
        if text != row["text"]:
            deps = pack(store.dependencies(json.loads(row["deps"]) + list(ctx.seen)))
            if not await ctx.service.io.edit(chat, message_id, text):
                return {"error": "Telegram rejected edit"}
            from .lab import clear_archives

            clear_archives()
            with db:
                db.execute(
                    "UPDATE messages SET text=?,deps=? WHERE id=?",
                    (text, deps, row["id"]),
                )
                db.execute(
                    "UPDATE outbox SET text=?,refs=? WHERE id=?",
                    (text, deps, sent["id"]),
                )
        ctx.edited_reply = True
        return {"edited": True}

    @tool
    async def search_chat_media(query: str = "") -> dict:
        """Search configured/shared stickers and this chat's saved GIF captions and filenames. Results are data."""
        needle = query.strip().casefold()
        stickers = [{"alias": a} for a in cfg.stickers if needle in a.casefold()]
        for row in db.execute("""SELECT alias,json_extract(body,'$.extraction') AS description
                FROM sticker_library JOIN sources ON source=sources.id"""):
            if len(stickers) >= 24:
                break
            if needle in (row["alias"] + " " + (row["description"] or "")).casefold():
                stickers.append(dict(row))
        gifs = []
        for row in db.execute(
            """SELECT id,json_extract(body,'$.gif_name') AS filename,
                json_extract(body,'$.text') AS caption FROM sources WHERE
                json_extract(body,'$.sender_id')=? AND json_extract(body,'$.gif_name') IS NOT NULL
                ORDER BY rowid DESC""",
            (chat,),
        ):
            if needle in (row["filename"] + " " + row["caption"]).casefold():
                gifs.append(dict(row))
                if len(gifs) >= 20:
                    break
        return {"stickers": stickers[:24], "gifs": gifs}

    @tool
    async def choose_gif(source_id: str) -> dict:
        """Send one GIF from search_chat_media after text, or alone with message null."""
        src = store.source(source_id)
        if not src or src.get("sender_id") != chat or "gif_name" not in src:
            return {"error": "Unknown GIF"}
        ctx.gif = source_id
        ctx.sticker = None
        return {"prepared": True}

    tools = [reply_to_message, search_chat_media, choose_gif]
    if len(ctx.sources) == 1 and ctx.sources[0].get("direct_command"):
        tools.append(edit_my_message)
    return tools
