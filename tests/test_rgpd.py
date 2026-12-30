"""Tests — Brique 6 : RGPD.

Couvre :
- _log_safe : jamais de contenu brut, retourne une forme courte
- /confidentialite : envoie la notice PRIVACY_NOTICE
- /oubliemoi : efface DB + RAM + annule jobs + renvoie keyboard remove
- Rappel IA dans _chat_flow tous les IA_REMINDER_EVERY échanges
- Pas de rappel IA quand l historique est vide ou hors intervalle
"""

import sys
import os
import asyncio
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from unittest.mock import AsyncMock, MagicMock, patch, call
from telegram import ReplyKeyboardRemove
import app as sophia_app
from app import _log_safe, PRIVACY_NOTICE, IA_REMINDER_EVERY, SophiaBot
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


def _make_update(chat_id=1, text="/oubliemoi"):
    update = MagicMock()
    update.effective_chat.id = chat_id
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


def _make_context_with_jobs(jobs=None):
    ctx = MagicMock()
    ctx.user_data = {"name": "Lina", "genre": "F", "state": "CHATTING", "_loaded": True}
    ctx.bot.send_chat_action = AsyncMock()
    ctx.bot.send_voice = AsyncMock()
    mock_jobs = [MagicMock() for _ in (jobs or [])]
    ctx.job_queue.get_jobs_by_name.return_value = mock_jobs
    return ctx, mock_jobs


# ---------------------------------------------------------------------------
# 1. _log_safe — jamais de contenu brut
# ---------------------------------------------------------------------------

def test_log_safe_returns_length_not_content():
    secret = "j'ai envie de mourir tellement je souffre"
    result = _log_safe(secret)
    assert secret not in result
    assert "[" in result  # format sécurisé


def test_log_safe_empty_string():
    assert _log_safe("") == "[vide]"


def test_log_safe_none_equivalent():
    assert _log_safe("") == "[vide]"


def test_log_safe_short_text():
    result = _log_safe("hi")
    assert "hi" not in result or len(result) < 20


def test_log_safe_long_text_truncated():
    long = "x" * 500
    result = _log_safe(long)
    assert len(result) < 50
    assert "500" in result  # indique la longueur réelle


# ---------------------------------------------------------------------------
# 2. /confidentialite
# ---------------------------------------------------------------------------

def test_confidentialite_sends_privacy_notice(tmp_path):
    bot = _make_bot(tmp_path)
    update = _make_update(text="/confidentialite")
    ctx = MagicMock()

    asyncio.run(bot.confidentialite(update, ctx))

    update.message.reply_text.assert_called_once()
    call_args = update.message.reply_text.call_args
    assert call_args[0][0] == PRIVACY_NOTICE


def test_privacy_notice_mentions_oubliemoi():
    assert "/oubliemoi" in PRIVACY_NOTICE


def test_privacy_notice_mentions_no_training():
    assert "entraîner" in PRIVACY_NOTICE or "entrainen" in PRIVACY_NOTICE.lower() or "entraîn" in PRIVACY_NOTICE


def test_privacy_notice_mentions_history_limit():
    assert "10" in PRIVACY_NOTICE


# ---------------------------------------------------------------------------
# 3. /oubliemoi — effacement complet + annulation jobs
# ---------------------------------------------------------------------------

def test_oubliemoi_deletes_db_data(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    bot.store.append_history(1, "user", "secret")
    update = _make_update(chat_id=1)
    ctx, _ = _make_context_with_jobs()

    asyncio.run(bot.oubliemoi(update, ctx))

    assert bot.store.get_user(1) is None
    assert bot.store.get_history(1) == []


def test_oubliemoi_clears_user_data_ram(tmp_path):
    bot = _make_bot(tmp_path)
    update = _make_update(chat_id=1)
    ctx, _ = _make_context_with_jobs()
    ctx.user_data["name"] = "Lina"

    asyncio.run(bot.oubliemoi(update, ctx))

    assert ctx.user_data == {}


def test_oubliemoi_cancels_scheduler_jobs(tmp_path):
    bot = _make_bot(tmp_path)
    update = _make_update(chat_id=1)
    ctx, mock_jobs = _make_context_with_jobs(jobs=["job1", "job2"])

    asyncio.run(bot.oubliemoi(update, ctx))

    for job in mock_jobs:
        job.schedule_removal.assert_called_once()


def test_oubliemoi_sends_keyboard_remove(tmp_path):
    bot = _make_bot(tmp_path)
    update = _make_update(chat_id=1)
    ctx, _ = _make_context_with_jobs()

    asyncio.run(bot.oubliemoi(update, ctx))

    call_kwargs = update.message.reply_text.call_args[1]
    assert isinstance(call_kwargs.get("reply_markup"), ReplyKeyboardRemove)


def test_oubliemoi_reply_mentions_messages_stopped(tmp_path):
    bot = _make_bot(tmp_path)
    update = _make_update(chat_id=1)
    ctx, _ = _make_context_with_jobs()

    asyncio.run(bot.oubliemoi(update, ctx))

    reply_text = update.message.reply_text.call_args[0][0]
    assert "automatique" in reply_text or "arrêtés" in reply_text


def test_oubliemoi_no_crash_when_no_jobs(tmp_path):
    bot = _make_bot(tmp_path)
    update = _make_update(chat_id=42)
    ctx, _ = _make_context_with_jobs(jobs=[])

    asyncio.run(bot.oubliemoi(update, ctx))  # ne doit pas planter


# ---------------------------------------------------------------------------
# 4. Rappel IA dans _chat_flow
# ---------------------------------------------------------------------------

def _build_history(n_exchanges: int) -> list[dict]:
    """n_exchanges paires user/assistant = 2*n messages."""
    h = []
    for i in range(n_exchanges):
        h.append({"role": "user", "content": f"msg{i}"})
        h.append({"role": "assistant", "content": f"resp{i}"})
    return h


def _make_chat_ctx(exchange_count=0):
    ctx = MagicMock()
    ctx.user_data = {
        "name": "Lina", "genre": "F", "state": "CHATTING",
        "_loaded": True, "exchange_count": exchange_count
    }
    ctx.bot.send_chat_action = AsyncMock()
    return ctx


def _run_chat_flow(bot, exchange_count=0) -> str:
    """Lance _chat_flow et retourne le system prompt capturé."""
    update = MagicMock()
    update.effective_chat.id = 1
    update.message.reply_text = AsyncMock()
    ctx = _make_chat_ctx(exchange_count=exchange_count)
    captured = []

    async def capture(messages, temperature=0.6):
        captured.extend(messages)
        return "Réponse."

    with patch.object(bot.brain, "generate_response", new=capture):
        asyncio.run(bot._chat_flow(update, ctx, "test"))

    return captured[0]["content"] if captured else ""


def test_ia_reminder_injected_at_interval(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    # exchange_count = IA_REMINDER_EVERY - 1 → après +1 dans _chat_flow = IA_REMINDER_EVERY → trigger
    system = _run_chat_flow(bot, exchange_count=IA_REMINDER_EVERY - 1)
    assert "IA" in system or "thérapeute" in system


def test_ia_reminder_absent_for_new_user(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    # exchange_count = 0 → après +1 = 1 → pas de trigger
    system = _run_chat_flow(bot, exchange_count=0)
    assert "thérapeute" not in system


def test_ia_reminder_absent_between_intervals(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    # exchange_count = 5 → après +1 = 6 → pas de trigger (pas multiple de 10)
    system = _run_chat_flow(bot, exchange_count=5)
    assert "thérapeute" not in system


def test_ia_reminder_triggers_at_multiple_of_interval(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    # 2e occurrence : exchange_count = 2*IA_REMINDER_EVERY - 1 → trigger
    system = _run_chat_flow(bot, exchange_count=2 * IA_REMINDER_EVERY - 1)
    assert "IA" in system or "thérapeute" in system
