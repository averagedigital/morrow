import json
import shutil
from typing import Literal

from langchain_core.tools import tool

from .conversation import Agent as Conversation
from .diagnostics import recent
from .intent import Intent
from .jobs import busy, edit_code, read_code, submit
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

                @tool
                async def diagnostics(version: str = "", limit: int = 30) -> str:
                    """Inspect local runtime events and failure stacks across versions. Empty version selects all."""
                    return pack(
                        dict(
                            events=recent(ctx.store.root, limit, version),
                            diagnostic_hints=json.loads(ctx.store.value("dream:lessons", "[]")),
                            last_comparison=json.loads(ctx.store.value("dream:comparison", "null")),
                            storage=dict(
                                database_bytes=(ctx.store.root / "app.sqlite").stat().st_size,
                                free_bytes=shutil.disk_usage(ctx.store.root).free,
                            ),
                            last_poll=ctx.store.value("poll_ok"),
                            activity=ctx.service.stage,
                            inbox=dict(
                                db.execute("SELECT status,count(*) FROM inbox GROUP BY status")
                            ),
                            outbox=dict(
                                db.execute("SELECT status,count(*) FROM outbox GROUP BY status")
                            ),
                        )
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

                @tool
                async def development_status() -> str:
                    """Inspect the most recent local releases and pending edits."""
                    root = ctx.store.root
                    reports = []
                    jobs = (root / "jobs").glob("u*.*")
                    for job in sorted(jobs, key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
                        done = root / "results" / job.with_suffix(".done").name
                        stage = done.with_suffix(".stage")
                        state = (
                            done.read_text()
                            if done.exists()
                            else stage.read_text()
                            if stage.exists()
                            else "ожидает запуска"
                        )
                        reports.append({"job": job.stem, "status": state[:1200]})
                    from pathlib import Path

                    from .jobs import WORK

                    active = Path(__file__).resolve().parents[1]
                    pointer = root / "versions" / "active"
                    draft = []
                    for file in WORK.glob("*/*"):
                        original = active / file.relative_to(WORK)
                        if file.is_file() and (
                            not original.exists() or file.read_bytes() != original.read_bytes()
                        ):
                            draft.append(str(file.relative_to(WORK)))
                    return pack(
                        {
                            "running": active.name,
                            "active_and_backup": pointer.read_text() if pointer.exists() else "app",
                            "unapplied": sorted(draft),
                            "recent": reports,
                            "events": recent(root, 12),
                        }
                    )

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
                        "developer": [read_code, edit_code],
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
