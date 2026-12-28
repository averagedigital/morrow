"""Local supervisor. Runs as the same unprivileged user as the bot."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

BASE = Path("/app")
WORK = Path("/work")
DATA = Path("/data")
VERSIONS = DATA / "versions"
OUT = DATA / "results"
child = None
author = None


def parse(text):
    match = re.fullmatch(r"/(dev|apply)\s+(\S.{0,7999})", text, re.S)
    if not match:
        raise ValueError("invalid local task")
    return match.groups()


def save(path, text):
    tmp = path.with_suffix(".pending")
    tmp.write_text(text)
    tmp.replace(path)


def snapshot(root, destination):
    destination.mkdir()
    for name in ("morrow", "tests", "prompts"):
        folder = root / name
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("invalid source directory")
        target = destination / name
        target.mkdir()
        for path in folder.iterdir():
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError("invalid source file")
            if not re.fullmatch(r"[a-zA-Z0-9_]+\.(py|md)", path.name):
                raise ValueError("unsupported file: " + path.name[:60])
            shutil.copyfile(path, target / path.name)


def changes(root, candidate):
    def files(path):
        return {
            p.relative_to(path): p.read_bytes()
            for name in ("morrow", "tests", "prompts")
            for p in (path / name).iterdir()
            if p.is_file()
        }

    before, after = files(root), files(candidate)
    if before.keys() - after.keys():
        raise ValueError("missing source files")
    return sorted(str(p) for p in after if before.get(p) != after[p])


def activate(previous, candidate, launch, root):
    pointer = root / "active"
    try:
        launch(candidate)
        save(pointer, json.dumps([candidate.name, previous.name]))
    except Exception:
        launch(previous)
        raise


def stop(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(25)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def shutdown(*_):
    stop(author)
    stop(child)
    raise SystemExit(0)


def launch(path):
    global child
    stop(child)
    heartbeat = DATA / "heartbeat"
    started = time.time_ns()
    child = subprocess.Popen([sys.executable, "-m", "morrow"], cwd=path)
    for _ in range(160):
        if child.poll() is not None:
            raise RuntimeError(f"процесс бота завершился с кодом {child.returncode}")
        if heartbeat.exists() and heartbeat.stat().st_mtime_ns >= started:
            return
        time.sleep(0.5)
    raise RuntimeError("нет сигнала готовности от новой версии")


def develop(active, task):
    global author
    env = {
        k: os.environ[k]
        for k in ("PATH", "PYTHONDONTWRITEBYTECODE")
        if k in os.environ
    }
    env["HOME"] = "/tmp"
    author = subprocess.Popen(
        [sys.executable, "-m", "morrow.developer"],
        cwd=active,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        output, error = author.communicate(task, timeout=900)
    finally:
        stop(author)
    if author.returncode:
        # Never forward exception messages, source lines or credentials to Telegram.
        frames = re.findall(r'File "[^"]*/([\w.]+\.py)", line (\d+)', error)
        kinds = re.findall(r"^([\w.]+(?:Error|Exception|Timeout))\b", error, re.M)
        kind = kinds[-1] if kinds else f"exit {author.returncode}"
        detail = " → ".join(f"{f}:{line}" for f, line in frames[-4:])
        raise RuntimeError(f"разработка: {kind} {detail}")
    return output.strip()[-700:]


def current():
    pointer = VERSIONS / "active"
    if not pointer.exists():
        return BASE, None
    names = json.loads(pointer.read_text())
    if not all(re.fullmatch(r"app|u[0-9]+", s) for s in names):
        raise ValueError("invalid version")
    return tuple(BASE if s == "app" else VERSIONS / s for s in names)


def process(job):
    sid = job.stem
    result = OUT / f"{sid}.done"
    status = OUT / f"{sid}.stage"
    if result.exists():
        return
    active, backup = current()
    candidate = VERSIONS / sid
    if status.exists():
        save(
            result,
            "Обновление уже запущено."
            if active == candidate
            else "Работа прервалась. Исходники остались в редакторе.",
        )
        return
    try:
        save(status, "Читаю рабочую копию")
        action, task = parse(job.read_text())
        if action == "dev":
            save(status, "Разработчик редактирует рабочую копию")
            task = develop(active, task)
        save(status, "Сохраняю новую версию")
        snapshot(WORK, candidate)
        changed = changes(active, candidate)
        if not changed:
            shutil.rmtree(candidate)
            save(result, "Код не изменился. " + task[:700])
            return
        for path in candidate.joinpath("morrow").glob("*.py"):
            compile(path.read_text(), path.name, "exec")
        save(status, "Перезапускаю бота с новой версией")
        activate(active, candidate, launch, VERSIONS)
    except Exception as exc:
        if isinstance(exc, SyntaxError):
            reason = f"{exc.filename}:{exc.lineno} {exc.msg}"
        elif isinstance(exc, (ValueError, RuntimeError)):
            reason = str(exc)[:280]
        else:
            reason = type(exc).__name__
        if candidate.is_dir() and candidate != active:
            shutil.rmtree(candidate)
        save(result, f"Изменения не применены. {reason}. Правки сохранены в рабочей копии.")
        print(f"local_update_failed job={sid} error={type(exc).__name__}", flush=True)
        return
    save(result, f"Обновление запущено. {task[:700]}\nИзменены файлы: {', '.join(changed)[:500]}")
    if backup and backup != BASE and backup != active and backup.is_dir():
        shutil.rmtree(backup)


def main():
    if os.getuid() == 0:
        raise SystemExit("requires an unprivileged container")
    os.umask(0o077)
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    for folder in (VERSIONS, OUT, DATA / "jobs"):
        folder.mkdir(exist_ok=True)
    active, _ = current()
    if not (WORK / "morrow").exists():
        for name in ("tests", "prompts", "morrow"):
            shutil.copytree(active / name, WORK / name, dirs_exist_ok=True)
    launch(active)
    while child.poll() is None:
        for path in sorted((DATA / "jobs").glob("u*.ready")):
            if re.fullmatch("u[0-9]+", path.stem):
                process(path)
        time.sleep(1)
    raise SystemExit(child.returncode)


if __name__ == "__main__":
    main()
