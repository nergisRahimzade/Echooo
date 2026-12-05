"""Which language model Echo asks: Anthropic (Claude) or Google (Gemini), chosen by LLM_PROVIDER.

Both providers do the same one job for the agent and the style profile: given a system prompt and a
user message, optionally call tools for a few rounds, then answer with text that must be JSON
matching a schema. Callers parse and validate that JSON themselves.

  LLM_PROVIDER=anthropic   ANTHROPIC_API_KEY, AGENT_MODEL   (default: v1 behaviour)
  LLM_PROVIDER=gemini      GEMINI_API_KEY,    GEMINI_MODEL

Keys are never logged.
"""

from app.config import get_settings
from app.llm.base import LLMError, LLMProvider, LLMRefusal, RunTool

__all__ = ["LLMError", "LLMProvider", "LLMRefusal", "RunTool", "get_provider"]


def get_provider() -> LLMProvider:
    """The provider LLM_PROVIDER selects (read on every call, so a settings change takes effect)."""
    if get_settings().llm_provider == "gemini":
        from app.llm.gemini_provider import GeminiProvider

        return GeminiProvider()
    from app.llm.anthropic_provider import AnthropicProvider

    return AnthropicProvider()
