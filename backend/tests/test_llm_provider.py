"""LLM provider toggle: LLM_PROVIDER=anthropic|gemini, each with its own key, behind one interface.

Gemini is an httpx.MockTransport that records requests; field names checked are those of the
Gemini generateContent API reference. Anthropic keeps v1's own tests (test_agent_run.py).
"""

import asyncio
import json

import httpx
import pytest

from app.agent import run as agent_run
from app.agent.run import MAX_TOOL_ROUNDS, AgentError, interpret
from app.agent.tools import ToolContext
from app.config import MissingSettingsError, get_settings, load_settings
from app.llm import LLMError, LLMRefusal, get_provider
from app.llm.anthropic_provider import AnthropicProvider
from app.llm.gemini_provider import GeminiProvider
from app.services import style

GOOD = {"sentence": "Su istiyorum.", "confidence": 0.9, "language": "tr", "reason": "agree"}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def gemini_env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def answer(payload, finish="STOP", extra_parts=()):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return {"candidates": [{"content": {"role": "model", "parts": [*extra_parts, {"text": text}]}, "finishReason": finish}]}


def function_calls(*names):
    parts = [{"functionCall": {"name": n, "args": {"text": "su"} if n == "search_similar_sentences" else {}, "id": f"c{i}"},
              **({"thoughtSignature": "sig-abc"} if i == 0 else {})} for i, n in enumerate(names)]
    return {"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}]}


def fake_gemini(replies):
    """An httpx client whose Gemini answers are `replies` in order (dict = 200 JSON, int = that status)."""
    calls = []
    queue = list(replies)

    def handler(request):
        calls.append(request)
        reply = queue.pop(0)
        return httpx.Response(reply) if isinstance(reply, int) else httpx.Response(200, json=reply)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), calls


def body(request):
    return json.loads(request.content)


@pytest.fixture
def ctx(fake_db):
    return ToolContext(db=fake_db, user_id="u", session_id="s")


# ---------- toggle and keys ----------

def test_default_provider_is_anthropic_like_v1():
    s = load_settings(env_file=None)
    assert s.llm_provider == "anthropic" and s.gemini_model == "gemini-3.5-flash-lite"
    assert isinstance(get_provider(), AnthropicProvider)


def test_gemini_toggle_selects_gemini(gemini_env):
    assert isinstance(get_provider(), GeminiProvider)


def test_gemini_needs_its_own_key_not_anthropics(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(MissingSettingsError, match="GEMINI_API_KEY"):
        load_settings(env_file=None)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
    s = load_settings(env_file=None)  # no Anthropic key needed while Gemini is selected
    assert s.gemini_api_key == "test-gemini" and s.anthropic_api_key is None


def test_missing_gemini_key_listed_with_other_problems(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("MONGODB_URI")
    with pytest.raises(MissingSettingsError) as info:
        load_settings(env_file=None)
    assert "GEMINI_API_KEY" in str(info.value) and "MONGODB_URI" in str(info.value)


def test_unknown_provider_is_refused(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    with pytest.raises(MissingSettingsError):
        load_settings(env_file=None)


# ---------- Gemini provider ----------

def test_gemini_request_shape_and_key_in_header(gemini_env, ctx):
    client, calls = fake_gemini([answer(GOOD)])
    r = run(interpret(ctx, ["Su is tiyo rum"], [("Su istiyorum", 0.86)], "tr", provider=GeminiProvider(client)))
    assert r.sentence == "Su istiyorum." and r.tool_calls == []
    req = calls[0]
    assert req.url.path == "/v1beta/models/gemini-3.5-flash-lite:generateContent"
    assert req.headers["x-goog-api-key"] == "test-gemini"
    assert "key=" not in str(req.url)  # never in the URL: request URLs are logged
    b = body(req)
    assert b["systemInstruction"]["parts"][0]["text"]
    assert b["contents"][0]["role"] == "user" and "Su is tiyo rum" in b["contents"][0]["parts"][0]["text"]
    assert b["generationConfig"]["responseMimeType"] == "application/json"
    assert b["generationConfig"]["responseJsonSchema"]["required"]
    assert b["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}
    decls = b["tools"][0]["functionDeclarations"]
    assert {d["name"] for d in decls} >= {"search_similar_sentences", "get_personal_words"}
    assert all("parametersJsonSchema" in d for d in decls)
    assert b["toolConfig"] == {"functionCallingConfig": {"mode": "AUTO"}}


def test_gemini_tool_round_echoes_model_turn_and_returns_results(gemini_env, ctx):
    client, calls = fake_gemini([function_calls("search_similar_sentences", "get_personal_words"), answer(GOOD)])
    r = run(interpret(ctx, ["Su is tiyo rum"], [], "tr", provider=GeminiProvider(client)))
    assert r.tool_calls == ["search_similar_sentences", "get_personal_words"]
    contents = body(calls[1])["contents"]
    assert contents[1] == function_calls("search_similar_sentences", "get_personal_words")["candidates"][0]["content"]
    assert contents[1]["parts"][0]["thoughtSignature"] == "sig-abc"  # sent back unchanged
    assert contents[2]["role"] == "user"
    responses = [p["functionResponse"] for p in contents[2]["parts"]]  # all results in one turn
    assert [(x["name"], x["id"]) for x in responses] == [("search_similar_sentences", "c0"), ("get_personal_words", "c1")]
    assert all("result" in x["response"] for x in responses)


def test_gemini_tool_rounds_are_capped(gemini_env, ctx):
    client, calls = fake_gemini([function_calls("get_style_profile")] * MAX_TOOL_ROUNDS + [answer(GOOD)])
    r = run(interpret(ctx, ["x"], [], "tr", provider=GeminiProvider(client)))
    assert len(calls) == MAX_TOOL_ROUNDS + 1 and r.sentence == "Su istiyorum."
    assert body(calls[-1])["toolConfig"]["functionCallingConfig"]["mode"] == "NONE"
    assert all(body(c)["toolConfig"]["functionCallingConfig"]["mode"] == "AUTO" for c in calls[:-1])


def test_gemini_tool_error_is_reported_not_fatal(gemini_env, ctx, monkeypatch):
    async def boom(ctx, name, args):
        raise RuntimeError("db down")

    monkeypatch.setattr(agent_run, "run_tool", boom)
    client, calls = fake_gemini([function_calls("get_personal_words"), answer(GOOD)])
    run(interpret(ctx, ["x"], [], "tr", provider=GeminiProvider(client)))
    resp = body(calls[1])["contents"][2]["parts"][0]["functionResponse"]["response"]
    assert "db down" in resp["error"]


def test_gemini_thought_parts_are_not_the_answer(gemini_env, ctx):
    client, _ = fake_gemini([answer(GOOD, extra_parts=[{"text": "thinking...", "thought": True}])])
    assert run(interpret(ctx, ["x"], [], "tr", provider=GeminiProvider(client))).sentence == "Su istiyorum."


@pytest.mark.parametrize("reply, error", [
    ({"promptFeedback": {"blockReason": "SAFETY"}}, LLMRefusal),
    (answer(GOOD, finish="SAFETY"), LLMRefusal),
    ({"candidates": []}, LLMError),
    (500, LLMError),
    (429, LLMError),
])
def test_gemini_failures_raise(gemini_env, reply, error):
    client, _ = fake_gemini([reply])
    with pytest.raises(error):
        run(GeminiProvider(client).generate_json(system="s", user_message="u", schema={"type": "object"}))


@pytest.mark.parametrize("reply", [answer("not json"), answer({"sentence": "x"}), {"promptFeedback": {"blockReason": "OTHER"}}, 503])
def test_gemini_bad_answers_become_agent_error(gemini_env, ctx, reply):
    client, _ = fake_gemini([reply])
    with pytest.raises(AgentError):
        run(interpret(ctx, ["x"], [], "tr", provider=GeminiProvider(client)))


def test_gemini_without_key_is_an_llm_error(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")  # settings load; the Gemini key is simply absent
    get_settings.cache_clear()
    client, calls = fake_gemini([answer(GOOD)])
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        run(GeminiProvider(client).generate_json(system="s", user_message="u", schema={"type": "object"}))
    assert calls == []


def test_interpret_uses_the_toggle_when_nothing_is_passed(gemini_env, ctx, monkeypatch):
    client, calls = fake_gemini([answer(GOOD)])
    monkeypatch.setattr("app.llm.gemini_provider.httpx.AsyncClient", lambda **kw: client)
    assert run(interpret(ctx, ["x"], [], "tr")).sentence == "Su istiyorum."
    assert len(calls) == 1 and "generativelanguage.googleapis.com" == calls[0].url.host


def test_style_profile_through_gemini(gemini_env, monkeypatch):
    profile = {k: ([] if k in ("favourite_words", "common_phrases") else "x") for k in style.STYLE_SCHEMA["required"]}
    client, calls = fake_gemini([answer(profile)])
    monkeypatch.setattr("app.llm.gemini_provider.httpx.AsyncClient", lambda **kw: client)
    assert run(style.summarize_style(["Merhaba abi"])) == profile
    b = body(calls[0])
    assert b["generationConfig"]["responseJsonSchema"] == style.STYLE_SCHEMA and "tools" not in b
