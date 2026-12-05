"""The shared shape of a language-model provider (see app/llm/__init__.py)."""

from collections.abc import Awaitable, Callable
from typing import Protocol

# run_tool(name, args) -> the tool's result as text. Raising is fine: the provider reports the
# error back to the model as the tool's result instead of failing the whole request.
RunTool = Callable[[str, dict], Awaitable[str]]


class LLMError(RuntimeError):
    """The model could not be reached or returned an error."""


class LLMRefusal(LLMError):
    """The model (or its safety filter) declined the request."""


class LLMProvider(Protocol):
    name: str

    async def generate_json(
        self,
        *,
        system: str,
        user_message: str,
        schema: dict,
        tools: list[dict] | None = None,
        run_tool: RunTool | None = None,
        max_tool_rounds: int = 0,
        effort: str = "low",
        cache_system: bool = False,
    ) -> tuple[str, list[str]]:
        """Return (final answer text, names of the tools called, in order).

        `tools` use the Anthropic tool format ({name, description, input_schema}); each provider
        converts them. After `max_tool_rounds` rounds of tool calls, tools are switched off and the
        model must answer. Raises LLMError / LLMRefusal.
        """
        ...
