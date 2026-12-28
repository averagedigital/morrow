import re
from pathlib import Path

from langchain_core.tools import tool

from .store import atomic

WORK = Path("/work")


def busy(root):
    return any(
        not (root / "results" / (job.stem + ".done")).exists()
        for job in (root / "jobs").glob("u*.ready")
    )


def submit(ctx, text):
    if busy(ctx.store.root):
        return "Рабочую копию уже меняет другой процесс. Сначала посмотри development_status."
    if not re.fullmatch(r"/(?:dev|apply)\s+\S.{0,7999}", text, re.S):
        return "Нужно описание изменения до 8000 символов."
    sid = ctx.sources[0]["id"]
    path = ctx.store.root / "jobs" / f"{sid}.job"
    if not path.exists() and not path.with_suffix(".ready").exists():
        atomic(path, text.encode())
    return "Изменения переданы локальному процессу. Окончательный статус появится после запуска."


def results(service):
    root = service.store.root
    for job in (root / "jobs").glob("u*.job"):
        row = service.store.db.execute(
            "SELECT status FROM inbox WHERE id=?", (job.stem[1:],)
        ).fetchone()
        if row and row[0] == "done":
            job.replace(job.with_suffix(".ready"))
    for path in (root / "results").glob("u*.done"):
        sid = path.stem
        if not re.fullmatch("u[0-9]+", sid) or service.store.value("received:" + sid):
            continue
        if not service.store.source(sid):
            continue
        report = path.read_text()
        if report.startswith("Обновление запущено. "):
            report = (
                report.removeprefix("Обновление запущено. ")
                .split("\nИзменены файлы:", 1)[0]
                .strip()
            )
            report = report or "Обновление работает."
        with service.store.db:
            service.queue("job:" + sid, report, [sid], chat_id=service.cfg.telegram_owner_id)
            service.store.set("received:" + sid, 1)


def source_path(name):
    if not re.fullmatch(r"(?:morrow|tests)/[a-zA-Z0-9_]+\.py|prompts/[a-zA-Z0-9_]+\.md", name):
        raise ValueError("invalid workspace path")
    path = WORK / name
    if path.resolve() != path:
        raise ValueError("invalid link")
    return path


@tool
async def read_code(path: str = "", offset: int = 0) -> str:
    """List local bot source files or read a file in the persistent draft, starting at character offset."""
    if not path:
        return "\n".join(sorted(str(p.relative_to(WORK)) for p in WORK.glob("*/*") if p.is_file()))
    return source_path(path).read_text()[offset : offset + 16000]


@tool
async def edit_code(path: str, before: str, after: str) -> str:
    """Edit a unique exact fragment in the draft. Empty before creates a new file. No Git. Apply only after all edits."""
    if busy(Path("/data")):
        return "Копия занята, файл не изменён."
    target = source_path(path)
    if target.exists():
        text = target.read_text()
        if not before or text.count(before) != 1:
            return "Фрагмент не уникален или изменился. Прочитай файл заново."
        text = text.replace(before, after)
    elif before:
        return "Файл не найден."
    else:
        text = after
    atomic(target, text.encode())
    return f"Сохранено в рабочую копию: {path}"
