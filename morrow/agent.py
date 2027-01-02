from typing import Literal

from langchain_core.tools import tool

from .conversation import Agent as Conversation
from .intent import Intent
from .jobs import busy, edit_code, read_code, runtime_tools, submit
from .lab import turn
from .research import search
from .store import pack


class Agent(Conversation):
    async def intent(self, text, recent, reply_to):
        if text.startswith("/"):
            return Intent.plain({"/pause": "pause", "/resume": "resume"}.get(text.strip(), "talk"))
        return await super().intent(text, recent, reply_to)

    async def run(self, ctx):
        db = ctx.store.db
        if any(
            s.get("forwarded") and s.get("text", "").strip().startswith("/") for s in ctx.sources
        ):
            return dict(message=None, evidence_ids=[])
        if ctx.mode == "interactive" and len(ctx.sources) == 1:
            src = ctx.sources[0]
            trusted = (
                src.get("direct_command")
                and src.get("sender_id") == self.cfg.telegram_owner_id
                and not (
                    src.get("forwarded")
                    or src.get("edited")
                    or src.get("metadata", {}).get("edit_date")
                    or src.get("file")
                )
            )
        if ctx.mode == "interactive" and not ctx.controls:
            if len(ctx.sources) == 1 and trusted:

                def can_edit():
                    return self.cfg.self_edit and not ctx.concurrent and not busy(ctx.store.root)

                diagnostics, development_status = runtime_tools(
                    ctx.store.root, db, lambda: ctx.service.stage
                )

                @tool
                async def send_update(text: str) -> str:
                    """Send an intermediate progress message to the owner now and continue the task."""
                    if not text.strip() or len(text) > 700:
                        return "Нужна короткая реплика"
                    sid = src["id"]
                    key = f"progress:{sid}:"
                    idx = db.execute(
                        "SELECT count(*) FROM outbox WHERE id LIKE ?", (key + "%",)
                    ).fetchone()[0]
                    key += str(idx)
                    with db:
                        ctx.service.queue(key, text, [sid], chat_id=ctx.chat_id)
                    await ctx.service.drain(only=key + ":0")
                    return db.execute(
                        "SELECT status FROM outbox WHERE id=?", (key + ":0",)
                    ).fetchone()[0]

                db.execute("""CREATE TABLE IF NOT EXISTS delegations(
                    id INTEGER PRIMARY KEY, source TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                    owner INTEGER NOT NULL, thread TEXT NOT NULL, role TEXT NOT NULL,
                    task TEXT NOT NULL, answer TEXT NOT NULL)""")

                @tool
                async def list_workers() -> str:
                    """List actual delegated chats and their last completed assignment."""
                    return pack(
                        [
                            dict(row)
                            for row in db.execute(
                                """SELECT thread,role,substr(task,1,160) AS task,max(id) AS turn
                        FROM delegations WHERE owner=? GROUP BY thread ORDER BY turn DESC LIMIT 25""",
                                (ctx.chat_id,),
                            )
                        ]
                    )

                @tool
                async def delegate(
                    role: Literal["research", "analysis", "developer"],
                    task: str,
                    thread: str = "",
                ) -> str:
                    """Run an independent agent now. Blank thread creates a chat. Reuse an ID from list_workers to continue."""
                    if not task.strip() or len(task) > 4000:
                        return "Передай конкретную задачу до 4000 символов."
                    if role == "developer" and not can_edit():
                        return "Self-editing is disabled"
                    turns = []
                    if thread:
                        turns = db.execute(
                            """SELECT task,answer FROM delegations
                            WHERE owner=? AND thread=? AND role=? ORDER BY id DESC LIMIT 6""",
                            (ctx.chat_id, thread, role),
                        ).fetchall()
                        if not turns:
                            return "Ветка этой роли не найдена. Проверь list_workers."
                    else:
                        from uuid import uuid4

                        thread = uuid4().hex[:16]
                    tools = {
                        "research": [web_search],
                        "analysis": [],
                        "developer": [read_code, edit_code, diagnostics, development_status],
                    }[role]
                    answer = (
                        await turn(
                            f"Ты отдельный исполнитель {role}. Кратко сообщи оркестратору результат и нерешённые вопросы. Не меняй файлы вне роли developer. Не запускай обновление сам. "
                            + pack({"history": [dict(v) for v in reversed(turns)], "task": task}),
                            tools,
                        )
                    )[:6000]
                    if not answer:
                        return "Исполнитель не дал ответа."
                    with db:
                        db.execute(
                            "INSERT INTO delegations(source,owner,thread,role,task,answer) VALUES(?,?,?,?,?,?)",
                            (src["id"], ctx.chat_id, thread, role, task, answer),
                        )
                    return pack(dict(thread=thread, role=role, answer=answer[:1200]))

                @tool
                async def start_development(task: str) -> str:
                    """Submit a self-contained assignment with scope and acceptance criteria."""
                    if not task.strip():
                        return "Provide an explicit assignment."
                    return submit(ctx, "/dev " + task.strip())

                @tool
                async def apply_code(summary: str) -> str:
                    """Activate completed local edits after this reply. Provide a short functional summary. No push or approval."""
                    return submit(ctx, "/apply " + summary.strip()[:700])

                ctx.controls.update(
                    development_status=development_status,
                    diagnostics=diagnostics,
                    send_update=send_update,
                    list_workers=list_workers,
                    delegate=delegate,
                )
                if self.cfg.self_edit:
                    ctx.controls["read_code"] = read_code
                if can_edit():
                    ctx.controls.update(
                        start_development=start_development,
                        edit_code=edit_code,
                        apply_code=apply_code,
                    )
            if ctx.sources and all(not s.get("forwarded") for s in ctx.sources):

                @tool
                async def web_search(query: str) -> str:
                    """Search public web when requested. No client names, personal details, secrets or history."""
                    return await search(query)

                ctx.controls["web_search"] = web_search
        return await super().run(ctx)
