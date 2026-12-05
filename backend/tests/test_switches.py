"""Echo v2 switches: NOISE_CLEANUP, RERANKER, LEARN_ON_FIX come from config and start off."""

import asyncio

import pytest
from pydantic import ValidationError

from app.config import get_settings
from app.services import learning_hook


def fresh():
    get_settings.cache_clear()
    return get_settings()


def test_all_switches_default_off():
    s = fresh()
    assert s.noise_cleanup == "off" and s.reranker is False and s.learn_on_fix is False


def test_switches_read_on_off_from_env(monkeypatch):
    monkeypatch.setenv("NOISE_CLEANUP", "wiener")
    monkeypatch.setenv("RERANKER", "on")
    monkeypatch.setenv("LEARN_ON_FIX", "on")
    s = fresh()
    assert s.noise_cleanup == "wiener" and s.reranker is True and s.learn_on_fix is True
    monkeypatch.setenv("RERANKER", "off")
    assert fresh().reranker is False


def test_unknown_noise_mode_is_refused(monkeypatch):
    monkeypatch.setenv("NOISE_CLEANUP", "max")
    with pytest.raises((ValidationError, Exception)):
        fresh()


def test_learning_hook_does_nothing_while_learn_on_fix_is_off(fake_db):
    fresh()
    assert asyncio.run(learning_hook.on_confirm(fake_db, "u", "s1", {"version_id": "v"})) is None
