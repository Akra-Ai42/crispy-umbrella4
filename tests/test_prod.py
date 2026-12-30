"""Tests — Brique 7 : Prod (rate-limiting + fallback LLM).

Couvre :
- RateLimiter : messages acceptés sous la limite
- RateLimiter : message refusé quand limite atteinte
- RateLimiter : fenêtre glissante — libère après expiration
- RateLimiter : isolation entre utilisateurs
- SophiaBrain._call_api : succès
- SophiaBrain._call_api : retourne None sur erreur HTTP
- SophiaBrain._call_api : retourne None sur erreur réseau
- SophiaBrain.generate_response : retourne Together si OK
- SophiaBrain.generate_response : bascule sur fallback GPU si Together échoue
- SophiaBrain.generate_response : message de fallback si tout échoue
- handle_message : bloqué par rate-limiter → message doux, pas de traitement
- handle_message : message doux ne contient pas de culpabilité
"""

import sys
import os
import asyncio
import pytest
from time import monotonic
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app as sophia_app
from app import SophiaBot, SophiaBrain
from rate_limiter import RateLimiter
from db import MemoryStore


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_bot(tmp_path):
    store = MemoryStore(db_path=str(tmp_path / "test.db"))
    with patch.object(sophia_app, "TELEGRAM_BOT_TOKEN", "fake:token"), \
         patch.object(sophia_app, "TOGETHER_API_KEY", "fake"), \
         patch("app.Application") as mock_app_cls, \
         patch("app.MemoryStore", return_value=store), \
         patch("app.build_tts", return_value=MagicMock()):
        mock_app = MagicMock()
        mock_app_cls.builder.return_value.token.return_value.build.return_value = mock_app
        bot = SophiaBot()
    bot.store = store
    return bot


def _make_update(chat_id=1, text="salut"):
    update = MagicMock()
    update.effective_chat.id = chat_id
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


def _make_context(name="Lina", genre="F", state="CHATTING"):
    ctx = MagicMock()
    ctx.user_data = {
        "name": name, "genre": genre, "state": state,
        "_loaded": True, "exchange_count": 0
    }
    ctx.bot.send_chat_action = AsyncMock()
    ctx.bot.send_voice = AsyncMock()
    return ctx


# ---------------------------------------------------------------------------
# 1. RateLimiter
# ---------------------------------------------------------------------------

def test_rate_limiter_allows_under_limit():
    rl = RateLimiter(max_messages=5, window_seconds=60)
    for _ in range(5):
        assert rl.is_allowed(1) is True


def test_rate_limiter_blocks_at_limit():
    rl = RateLimiter(max_messages=3, window_seconds=60)
    rl.is_allowed(1)
    rl.is_allowed(1)
    rl.is_allowed(1)
    assert rl.is_allowed(1) is False


def test_rate_limiter_isolates_users():
    rl = RateLimiter(max_messages=2, window_seconds=60)
    rl.is_allowed(1)
    rl.is_allowed(1)
    # user 1 est bloqué, user 2 doit passer
    assert rl.is_allowed(1) is False
    assert rl.is_allowed(2) is True


def test_rate_limiter_reset_clears_user():
    rl = RateLimiter(max_messages=1, window_seconds=60)
    rl.is_allowed(1)
    assert rl.is_allowed(1) is False
    rl.reset(1)
    assert rl.is_allowed(1) is True


def test_rate_limiter_window_expires():
    rl = RateLimiter(max_messages=2, window_seconds=1)
    rl.is_allowed(1)
    rl.is_allowed(1)
    assert rl.is_allowed(1) is False
    # Simule l expiration en modifiant les timestamps
    q = rl._timestamps[1]
    # Vieillir tous les timestamps de 2 secondes
    old_times = list(q)
    q.clear()
    for t in old_times:
        q.append(t - 2)
    assert rl.is_allowed(1) is True


# ---------------------------------------------------------------------------
# 2. SophiaBrain._call_api
# ---------------------------------------------------------------------------

def _make_brain():
    with patch.object(sophia_app, "TOGETHER_API_KEY", "key"):
        return SophiaBrain()


def _mock_http(status=200, content=None, raise_exc=None):
    fake_response = MagicMock()
    fake_response.status_code = status
    fake_response.text = "error"
    if content:
        fake_response.json.return_value = {
            "choices": [{"message": {"content": content}}]
        }
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    if raise_exc:
        mock_client.post = AsyncMock(side_effect=raise_exc)
    else:
        mock_client.post = AsyncMock(return_value=fake_response)
    return mock_client


def test_call_api_returns_text_on_success():
    brain = _make_brain()
    mock_client = _mock_http(200, "Bonjour !")
    with patch("app.httpx.AsyncClient", return_value=mock_client):
        result = asyncio.run(brain._call_api("http://api", "key", [], 0.6))
    assert result == "Bonjour !"


def test_call_api_returns_none_on_http_error():
    brain = _make_brain()
    mock_client = _mock_http(500)
    with patch("app.httpx.AsyncClient", return_value=mock_client):
        result = asyncio.run(brain._call_api("http://api", "key", [], 0.6))
    assert result is None


def test_call_api_returns_none_on_network_error():
    brain = _make_brain()
    mock_client = _mock_http(raise_exc=Exception("timeout"))
    with patch("app.httpx.AsyncClient", return_value=mock_client):
        result = asyncio.run(brain._call_api("http://api", "key", [], 0.6))
    assert result is None


def test_call_api_strips_ia_self_reference():
    brain = _make_brain()
    mock_client = _mock_http(200, "En tant qu'intelligence artificielle, je suis là.")
    with patch("app.httpx.AsyncClient", return_value=mock_client):
        result = asyncio.run(brain._call_api("http://api", "key", [], 0.6))
    assert "intelligence artificielle" not in result
    assert "Sophia" in result


# ---------------------------------------------------------------------------
# 3. SophiaBrain.generate_response — fallback LLM
# ---------------------------------------------------------------------------

def test_generate_response_returns_together_if_ok():
    brain = _make_brain()
    with patch.object(brain, "_call_api", new=AsyncMock(return_value="Réponse Together.")):
        result = asyncio.run(brain.generate_response([]))
    assert result == "Réponse Together."


def test_generate_response_fallback_when_together_fails():
    brain = _make_brain()
    call_count = {"n": 0}

    async def mock_call(url, key, messages, temp):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return None  # Together échoue
        return "Réponse GPU."

    with patch.object(sophia_app, "FALLBACK_API_URL", "http://gpu/v1/chat/completions"), \
         patch.object(brain, "_call_api", new=mock_call):
        result = asyncio.run(brain.generate_response([]))

    assert result == "Réponse GPU."
    assert call_count["n"] == 2


def test_generate_response_hardcoded_fallback_when_all_fail():
    brain = _make_brain()
    with patch.object(brain, "_call_api", new=AsyncMock(return_value=None)), \
         patch.object(sophia_app, "FALLBACK_API_URL", "http://gpu"):
        result = asyncio.run(brain.generate_response([]))
    assert "Je suis là" in result


def test_generate_response_no_fallback_call_when_together_ok():
    brain = _make_brain()
    call_count = {"n": 0}

    async def mock_call(url, key, messages, temp):
        call_count["n"] += 1
        return "OK"

    with patch.object(sophia_app, "FALLBACK_API_URL", "http://gpu"), \
         patch.object(brain, "_call_api", new=mock_call):
        asyncio.run(brain.generate_response([]))

    assert call_count["n"] == 1  # Together OK → pas de fallback


# ---------------------------------------------------------------------------
# 4. handle_message — rate-limiter intégré
# ---------------------------------------------------------------------------

def test_handle_message_blocked_by_rate_limiter(tmp_path):
    bot = _make_bot(tmp_path)
    bot.rate_limiter = MagicMock()
    bot.rate_limiter.is_allowed.return_value = False
    update = _make_update()
    ctx = _make_context()

    with patch.object(bot, "_chat_flow", new=AsyncMock()) as mock_chat:
        asyncio.run(bot.handle_message(update, ctx))

    mock_chat.assert_not_called()
    update.message.reply_text.assert_called_once()


def test_handle_message_rate_limit_message_no_guilt(tmp_path):
    bot = _make_bot(tmp_path)
    bot.rate_limiter = MagicMock()
    bot.rate_limiter.is_allowed.return_value = False
    update = _make_update()
    ctx = _make_context()

    asyncio.run(bot.handle_message(update, ctx))

    reply = update.message.reply_text.call_args[0][0]
    # Pas de culpabilité ni reproche
    assert "trop" not in reply.lower() or "inspiration" in reply.lower()
    assert "❤️" in reply or "respir" in reply.lower()
