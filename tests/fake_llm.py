"""A scripted stand-in for a real LLM, so the dry-run loop and the Patient agent's
turn rules can be tested offline. Each chat() call consumes the next script step:
a string (spoken text) or a (text, tool_name) tuple."""

import json

from livekit.agents import llm
from livekit.agents.llm import ChatChunk, ChoiceDelta, FunctionToolCall
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS


class ScriptedLLM(llm.LLM):
    def __init__(self, script):
        super().__init__()
        self.script = list(script)
        self.contexts: list[llm.ChatContext] = []

    @property
    def model(self) -> str:
        return "scripted"

    def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, **_):
        self.contexts.append(chat_ctx.copy())
        step = self.script.pop(0) if self.script else ""
        return _Stream(self, step, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class _Stream(llm.LLMStream):
    def __init__(self, owner, step, **kw):
        super().__init__(owner, **kw)
        self._step = step

    async def _run(self) -> None:
        text, tool = (self._step, None) if isinstance(self._step, str) else self._step
        calls = [FunctionToolCall(name=tool, arguments=json.dumps({"reason": "done"}), call_id="call_1")] if tool else []
        if text or calls:
            self._event_ch.send_nowait(
                ChatChunk(id="scripted", delta=ChoiceDelta(role="assistant", content=text or None, tool_calls=calls))
            )
