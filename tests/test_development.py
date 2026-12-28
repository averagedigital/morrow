import os
from pathlib import Path

import pytest

from deploy.control import parse, snapshot


def test_local_jobs_cannot_publish():
    assert parse("/dev add web tool") == ("dev", "add web tool")
    assert parse("/apply Изменил поиск") == ("apply", "Изменил поиск")
    for bad in ("/push 123 abcdef123456", "/release 123 abcdef123456", "/dev "):
        with pytest.raises(ValueError):
            parse(bad)


def test_draft_is_separate_from_running_code(tmp_path):
    draft = tmp_path / "work"
    for folder in ("morrow", "tests", "prompts"):
        (draft / folder).mkdir(parents=True)
    file = draft / "morrow/tool.py"
    file.write_text("answer=42")
    first = tmp_path / "first"
    snapshot(draft, first)
    file.write_text("answer=43")
    assert (first / "morrow/tool.py").read_text() == "answer=42"
    os.symlink(Path("/etc/passwd"), draft / "morrow/alias.py")
    with pytest.raises(ValueError):
        snapshot(draft, tmp_path / "second")


def test_failed_launch_keeps_current_and_draft(tmp_path):
    from deploy.control import activate

    old, candidate = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    candidate.mkdir()
    starts = []

    def launch(path):
        starts.append(path)
        if path == candidate:
            raise RuntimeError("startup failed")
        return "running"

    with pytest.raises(RuntimeError, match="startup failed"):
        activate(old, candidate, launch, tmp_path)
    assert starts == [candidate, old]
    assert not (tmp_path / "active").exists()
    assert old.exists() and candidate.exists()
