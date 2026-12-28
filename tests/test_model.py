from langchain_core.messages import HumanMessage

from morrow.intent import Intent
from morrow.model import FreeHandModel


async def test_chatgpt_structured_reply_without_api_keys(monkeypatch):
    async def request(op, **payload):
        assert op == "model"
        assert payload["tools"][0]["name"] == "Intent"
        assert payload["items"][0]["content"][0]["text"] == "hello"
        return dict(
            text="",
            calls=[
                dict(name="Intent", call_id="a", arguments=Intent.plain("talk").model_dump_json())
            ],
        )

    monkeypatch.setattr("morrow.model.request", request)
    result = (
        await FreeHandModel()
        .with_structured_output(Intent, method="function_calling")
        .ainvoke([HumanMessage(content="hello")])
    )
    assert result.action == "talk"


async def test_model_calls_do_not_wait_for_busy_shells(monkeypatch):
    import asyncio
    import json
    import runpy
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    monkeypatch.setitem(sys.modules, "freehand", SimpleNamespace(session=None))
    monkeypatch.setitem(sys.modules, "freehand.runtime", SimpleNamespace(auth=None))
    monkeypatch.setitem(sys.modules, "model", SimpleNamespace(complete=lambda request: "ok"))
    runner = runpy.run_path(str(Path(__file__).parents[1] / "deploy/lab/runner.py"))
    for _ in range(4):
        await runner["guard"].acquire()
    reader = asyncio.StreamReader()
    reader.feed_data(b'{"operation":"model"}\n')
    output = []
    writer = SimpleNamespace(write=output.append, drain=AsyncMock(), close=lambda: None)
    await asyncio.wait_for(runner["handle"](reader, writer), 1)
    assert json.loads(output[0]) == {"result": "ok"}
