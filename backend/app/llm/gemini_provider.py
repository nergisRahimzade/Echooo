"""Google Gemini provider (REST generateContent over httpx, no SDK).

Field names follow the Gemini API reference for models.generateContent:
  POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent
  body: systemInstruction, contents[{role, parts}], tools[{functionDeclarations[{name, description,
        parametersJsonSchema}]}], toolConfig.functionCallingConfig.mode (AUTO | NONE),
        generationConfig{responseMimeType: application/json, responseJsonSchema, maxOutputTokens,
        thinkingConfig.thinkingLevel}
  reply: candidates[0].content.parts[] with text or functionCall{name, args, id};
         candidates[0].finishReason; promptFeedback.blockReason.
The key goes in the x-goog-api-key header, never in the URL (request URLs are logged).
Each model turn is sent back exactly as received, so Gemini 3 thought signatures are kept.
Tool results go back as functionResponse parts {name, id, response} in a "user" turn.
"""

import asyncio
import copy

import httpx

from app.config import get_settings
from app.llm.base import LLMError, LLMRefusal, RunTool

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# Echo's effort setting -> Gemini thinkingLevel (gemini-3.5-flash-lite supports minimal..high).
THINKING_LEVELS = {"minimal": "MINIMAL", "low": "LOW", "medium": "MEDIUM", "high": "HIGH"}
REFUSED_FINISH = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "LANGUAGE"}


def to_function_declarations(tools: list[dict]) -> list[dict]:
    """Anthropic-format tools ({name, description, input_schema}) -> Gemini functionDeclarations."""
    return [
        {"name": t["name"], "description": t["description"], "parametersJsonSchema": t["input_schema"]}
        for t in tools
    ]


class GeminiProvider:
    name = "gemini"

    def __init__(self, client: httpx.AsyncClient | None = None):
        self.client = client

    async def _call(self, client: httpx.AsyncClient, body: dict) -> dict:
        s = get_settings()
        if not s.gemini_api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        try:
            res = await client.post(
                API.format(model=s.gemini_model),
                headers={"x-goog-api-key": s.gemini_api_key, "content-type": "application/json"},
                json=body,
            )
        except httpx.HTTPError as exc:
            raise LLMError(f"Cannot reach Gemini: {type(exc).__name__}") from exc
        if res.status_code == 429:
            raise LLMError("Gemini rate limit reached")
        if res.status_code != 200:
            raise LLMError(f"Gemini error {res.status_code}")
        try:
            return res.json()
        except ValueError as exc:
            raise LLMError("Gemini returned a non-JSON reply") from exc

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
        cache_system: bool = False,  # Gemini caches implicitly; nothing to set
    ) -> tuple[str, list[str]]:
        contents: list[dict] = [{"role": "user", "parts": [{"text": user_message}]}]
        tool_calls: list[str] = []
        generation_config = {
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
            "maxOutputTokens": 4000,
            "thinkingConfig": {"thinkingLevel": THINKING_LEVELS.get(effort, "LOW")},
        }
        own = self.client is None
        client = self.client or httpx.AsyncClient(timeout=20)
        try:
            for round_no in range(max_tool_rounds + 1):
                last_round = round_no == max_tool_rounds
                body: dict = {
                    "systemInstruction": {"parts": [{"text": system}]},
                    "contents": contents,
                    "generationConfig": generation_config,
                }
                if tools:
                    body["tools"] = [{"functionDeclarations": to_function_declarations(tools)}]
                    # After the last allowed tool round, tools are switched off: answer now.
                    body["toolConfig"] = {"functionCallingConfig": {"mode": "NONE" if last_round else "AUTO"}}
                data = await self._call(client, copy.deepcopy(body))

                if (data.get("promptFeedback") or {}).get("blockReason"):
                    raise LLMRefusal("Gemini declined this request")
                candidates = data.get("candidates") or []
                if not candidates:
                    raise LLMError("Gemini returned no answer")
                candidate = candidates[0]
                if candidate.get("finishReason") in REFUSED_FINISH:
                    raise LLMRefusal("Gemini declined this request")
                content = candidate.get("content") or {}
                parts = content.get("parts") or []
                calls = [p["functionCall"] for p in parts if "functionCall" in p]

                if calls and not last_round and run_tool is not None:
                    contents.append(content)  # verbatim: keeps any thoughtSignature
                    outputs = await asyncio.gather(
                        *(run_tool(c["name"], c.get("args") or {}) for c in calls), return_exceptions=True
                    )
                    responses = []
                    for call, out in zip(calls, outputs):
                        tool_calls.append(call["name"])
                        result = {"error": str(out)} if isinstance(out, Exception) else {"result": out}
                        part = {"name": call["name"], "response": result}
                        if call.get("id"):
                            part["id"] = call["id"]
                        responses.append({"functionResponse": part})
                    # All results go back in ONE turn.
                    contents.append({"role": "user", "parts": responses})
                    continue

                text = "".join(p.get("text", "") for p in parts if "text" in p and not p.get("thought"))
                return text, tool_calls
        finally:
            if own:
                await client.aclose()

        raise LLMError("Agent did not finish within the tool-round limit")
