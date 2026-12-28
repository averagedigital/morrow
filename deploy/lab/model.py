"""Non-agent model turn using the isolated request pattern in FreeHand 0.1.6."""

import json
import os
import tempfile
from pathlib import Path

from freehand import session
from freehand.runtime.agent import Agent
from freehand.runtime.compaction import SummaryRequest


def complete(data):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        config = session.new_config(
            root,
            interactive=False,
            overrides={
                "auth": "chatgpt",
                "provider": "openai-responses",
                "model": os.environ.get("MORROW_MODEL") or session.DEFAULT_MODEL,
                "reasoning_effort": "low",
                "project_instructions": False,
                "request_max_retries": 0,
            },
        )
        (root / "config.json").write_text(json.dumps(config))
        (root / "prompt.md").write_text(data["prompt"])
        agent = Agent(root)
        agent.log_to_stderr = False
        agent.start()
        request = SummaryRequest(agent)
        request.prompt = data["prompt"]
        request.items = data["items"]
        request.tools = data["tools"]
        agent._summary_request = request
        response = agent.call_model()
        if response.get("status") != "completed":
            raise RuntimeError("model did not complete")
        _, calls, text = agent.provider.digest(response, False)
        return dict(
            calls=calls,
            text=text,
            web=any(
                i.get("type") == "web_search_call" and i.get("status") == "completed"
                for i in response["output"]
            ),
        )
