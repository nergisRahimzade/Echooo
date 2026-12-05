"""The agent loop: read the guesses, look things up if needed, decide on ONE sentence.

The model (Claude or Gemini, chosen by LLM_PROVIDER; see app/llm) gets the Whisper candidates,
sound matches and context, may call memory tools (at most MAX_TOOL_ROUNDS rounds), and must
answer with JSON matching OUTPUT_SCHEMA (enforced by structured outputs, then validated again
with Pydantic).
"""

import json
import logging
import time
from typing import Literal

import anthropic
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.agent.prompt import OUTPUT_SCHEMA, SYSTEM_PROMPT, build_user_message
from app.agent.tools import TOOL_DEFINITIONS, ToolContext, run_tool
from app.config import get_settings
from app.llm import LLMError, LLMProvider, get_provider
from app.llm.anthropic_provider import FALLBACK_BETA, AnthropicProvider, get_client  # noqa: F401 (re-exported)

logger = logging.getLogger("echo.agent")

MAX_TOOL_ROUNDS = 3


class AgentResult(BaseModel):
    sentence: str
    confidence: float = Field(ge=0.0, le=1.0)
    language: Literal["tr", "en", "mixed"]
    reason: str
    tool_calls: list[str] = Field(default_factory=list)
    seconds: float = 0.0

    @field_validator("sentence", "reason")
    @classmethod
    def strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("confidence", mode="before")
    @classmethod
    def clamp(cls, v):
        return min(1.0, max(0.0, float(v)))


class AgentError(RuntimeError):
    """Claude could not be reached or did not produce a usable answer."""


async def interpret(
    ctx: ToolContext,
    candidates: list[str],
    sound_matches: list[tuple[str, float]],
    language_hint: str | None = None,
    personal_words: list[tuple[str, str]] | None = None,
    recent_turns: list[tuple[str, str]] | None = None,
    rejected: list[str] | None = None,
    client: anthropic.AsyncAnthropic | None = None,
    ranked: list[tuple[str, float]] | None = None,
    provider: LLMProvider | None = None,
) -> AgentResult:
    """Ask the agent for the one sentence the user meant.

    ranked: the reranker's top 5 (text, score), best first, when RERANKER is on (L6).
    """
    s = get_settings()
    # A provider or Claude client passed in (tests) wins; otherwise LLM_PROVIDER decides.
    if provider is None:
        provider = AnthropicProvider(client) if client is not None else get_provider()
    started = time.perf_counter()
    user_message = build_user_message(candidates, sound_matches, language_hint, personal_words, recent_turns, rejected, ranked)

    async def call_tool(name: str, args: dict) -> str:
        return await run_tool(ctx, name, args)  # looked up at call time (tests replace run_tool)

    try:
        text, tool_calls = await provider.generate_json(
            system=SYSTEM_PROMPT,
            user_message=user_message,
            schema=OUTPUT_SCHEMA,
            tools=TOOL_DEFINITIONS,
            run_tool=call_tool,
            max_tool_rounds=MAX_TOOL_ROUNDS,
            effort=s.agent_effort,
            cache_system=True,
        )
    except LLMError as exc:
        raise AgentError(str(exc)) from exc
    try:
        data = json.loads(text)
        return AgentResult(**data, tool_calls=tool_calls, seconds=round(time.perf_counter() - started, 2))
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        raise AgentError(f"Agent ({provider.name}) returned invalid JSON: {text[:200]}") from exc
