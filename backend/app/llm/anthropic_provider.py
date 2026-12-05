"""Anthropic (Claude) provider: the v1 agent loop, unchanged, behind the shared interface.

Uses the Messages API with structured outputs (output_config.format json_schema), prompt caching
on the system prompt, and server-side fallback for safety-filter refusals.
"""

import asyncio

import anthropic

from app.config import get_settings
from app.llm.base import LLMError, LLMRefusal, RunTool

# Server-side fallback: if a safety filter declines the request, the API reruns it on a
# suitable fallback model inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

_client: anthropic.AsyncAnthropic | None = None


def get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=get_settings().anthropic_api_key, max_retries=2, timeout=20.0)
    return _client


def _final_text(content) -> str:
    return next((b.text for b in content if getattr(b, "type", None) == "text"), "")


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, client: anthropic.AsyncAnthropic | None = None):
        self.client = client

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
        s = get_settings()
        client = self.client or get_client()
        messages: list[dict] = [{"role": "user", "content": user_message}]
        tool_calls: list[str] = []
        system_param = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}] if cache_system else system

        for round_no in range(max_tool_rounds + 1):
            last_round = round_no == max_tool_rounds
            kwargs: dict = {
                "model": s.agent_model,
                "max_tokens": 4000,
                "system": system_param,
                "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}},
                "betas": [FALLBACK_BETA],
                "fallbacks": "default",
                "messages": messages,
            }
            if tools:
                kwargs["tools"] = tools
                # After the last allowed tool round, tools are switched off: answer now.
                kwargs["tool_choice"] = {"type": "none"} if last_round else {"type": "auto"}
            try:
                response = await client.beta.messages.create(**kwargs)
            except anthropic.APIConnectionError as exc:
                raise LLMError(f"Cannot reach Claude: {exc}") from exc
            except anthropic.RateLimitError as exc:
                raise LLMError("Claude rate limit reached") from exc
            except anthropic.APIStatusError as exc:
                raise LLMError(f"Claude error {exc.status_code}: {exc.message}") from exc

            if response.stop_reason == "refusal":
                raise LLMRefusal("Claude declined this request")

            if response.stop_reason == "tool_use" and not last_round and run_tool is not None:
                uses = [b for b in response.content if b.type == "tool_use"]
                messages.append({"role": "assistant", "content": response.content})
                outputs = await asyncio.gather(*(run_tool(u.name, u.input) for u in uses), return_exceptions=True)
                results = []
                for use, out in zip(uses, outputs):
                    tool_calls.append(use.name)
                    if isinstance(out, Exception):
                        results.append({"type": "tool_result", "tool_use_id": use.id, "content": f"Error: {out}", "is_error": True})
                    else:
                        results.append({"type": "tool_result", "tool_use_id": use.id, "content": out})
                # All results go back in ONE user message.
                messages.append({"role": "user", "content": results})
                continue

            return _final_text(response.content), tool_calls

        raise LLMError("Agent did not finish within the tool-round limit")
