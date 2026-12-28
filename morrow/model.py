"""Use the same signed-in FreeHand session for planning and background tasks."""

import json

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool

from .lab import request


class FreeHandModel(BaseChatModel):
    @property
    def _llm_type(self):
        return "freehand"

    def bind_tools(self, tools, **kwargs):
        schemas = []
        for tool in tools:
            spec = convert_to_openai_tool(tool)["function"]
            schemas.append({"type": "function", **spec})
        return self.bind(tools=schemas, tool_choice=kwargs.get("tool_choice"))

    def _generate(self, messages, **kwargs):
        raise NotImplementedError("Use ainvoke")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        prompt = []
        items = []
        for message in messages:
            if message.type == "system":
                prompt.append(message.text)
            elif message.type == "tool":
                items.append(
                    dict(
                        type="function_call_output",
                        call_id=message.tool_call_id,
                        output=message.text,
                    )
                )
            elif message.type == "ai":
                if message.text:
                    items.append(dict(role="assistant", content=message.text))
                for call in message.tool_calls:
                    items.append(
                        dict(
                            type="function_call",
                            name=call["name"],
                            call_id=call["id"],
                            arguments=json.dumps(call["args"]),
                        )
                    )
            else:
                items.append(
                    dict(role="user", content=[dict(type="input_text", text=message.text)])
                )
        tools = kwargs.get("tools", [])
        if tools and kwargs.get("tool_choice") not in (None, "auto", "none"):
            prompt.append(
                "Return your answer by calling the required function. Do not output plain text."
            )
        data = await request("model", prompt="\n".join(prompt), items=items, tools=tools)
        calls = [
            dict(name=c["name"], id=c["call_id"], args=json.loads(c["arguments"]))
            for c in data["calls"]
        ]
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content=data["text"], tool_calls=calls))]
        )
