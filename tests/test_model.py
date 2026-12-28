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
