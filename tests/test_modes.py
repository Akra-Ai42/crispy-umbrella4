"""Tests — Brique 4 : Modes de présence (clavier 5 rituels).

Couvre :
- Les 5 boutons sont dans PRESENCE_MODES
- _mode_flow appelle le LLM avec la bonne instruction
- _mode_flow sauvegarde dans l'historique DB
- handle_message route vers _mode_flow pour un bouton, _chat_flow sinon
- Le clavier PRESENCE_KEYBOARD est renvoyé après chaque échange en CHATTING
"""

import sys
import os
import asyncio
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from unittest.mock import AsyncMock, MagicMock, patch
import app as sophia_app
from app import PRESENCE_MODES, PRESENCE_KEYBOARD, SophiaBot
from db import MemoryStore


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_bot(tmp_path):
    store = MemoryStore(db_path=str(tmp_path / "test.db"))
    with patch.object(sophia_app, "TELEGRAM_BOT_TOKEN", "fake:token"), \
         patch.object(sophia_app, "TOGETHER_API_KEY", "fake"), \
         patch("app.Application") as mock_app_cls, \
         patch("app.MemoryStore", return_value=store):
        mock_app = MagicMock()
        mock_app_cls.builder.return_value.token.return_value.build.return_value = mock_app
        bot = SophiaBot()
    bot.store = store
    return bot


def _make_context(name="Lina", genre="F", state="CHATTING"):
    ctx = MagicMock()
    ctx.user_data = {"name": name, "genre": genre, "state": state, "_loaded": True}
    ctx.bot.send_chat_action = AsyncMock()
    return ctx


def _make_update(text, chat_id=1):
    update = MagicMock()
    update.effective_chat.id = chat_id
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


# ---------------------------------------------------------------------------
# 1. Structure de PRESENCE_MODES
# ---------------------------------------------------------------------------

def test_all_five_modes_present():
    expected = {"🫂 Vider son sac", "☀️ Coup de boost", "🌬️ Souffle", "🎉 Fierté", "🌙 Mot du soir"}
    assert set(PRESENCE_MODES.keys()) == expected


def test_each_mode_has_instruction_and_intro():
    for key, mode in PRESENCE_MODES.items():
        assert "instruction" in mode, f"'{key}' manque 'instruction'"
        assert "intro" in mode, f"'{key}' manque 'intro'"
        assert len(mode["instruction"]) > 20, f"'{key}' instruction trop courte"


def test_presence_keyboard_has_five_buttons():
    all_buttons = [btn.text for row in PRESENCE_KEYBOARD.keyboard for btn in row]
    assert len(all_buttons) == 5
    assert "🫂 Vider son sac" in all_buttons
    assert "🌙 Mot du soir" in all_buttons


def test_keyboard_is_persistent():
    assert PRESENCE_KEYBOARD.is_persistent is True


def test_keyboard_is_resized():
    assert PRESENCE_KEYBOARD.resize_keyboard is True


# ---------------------------------------------------------------------------
# 2. _mode_flow — LLM + historique
# ---------------------------------------------------------------------------

def test_mode_flow_calls_llm(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    update = _make_update("🌬️ Souffle")
    ctx = _make_context()

    with patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Respire doucement.")):
        asyncio.run(bot._mode_flow(update, ctx, "🌬️ Souffle"))

    update.message.reply_text.assert_called_once()
    assert update.message.reply_text.call_args[0][0] == "Respire doucement."


def test_mode_flow_injects_mode_instruction_in_system_prompt(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    update = _make_update("🫂 Vider son sac")
    ctx = _make_context()
    captured_messages = []

    async def capture(messages, temperature=0.6):
        captured_messages.extend(messages)
        return "Je t'écoute."

    with patch.object(bot.brain, "generate_response", new=capture):
        asyncio.run(bot._mode_flow(update, ctx, "🫂 Vider son sac"))

    system_msg = captured_messages[0]["content"]
    assert "Écoute sans juger" in system_msg or "libérer" in system_msg


def test_mode_flow_saves_to_history(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    update = _make_update("🎉 Fierté", chat_id=1)
    ctx = _make_context()

    with patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Super !")):
        asyncio.run(bot._mode_flow(update, ctx, "🎉 Fierté"))

    history = bot.store.get_history(1)
    assert any(e["content"] == "🎉 Fierté" for e in history)
    assert any(e["content"] == "Super !" for e in history)


def test_mode_flow_returns_presence_keyboard(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina")
    update = _make_update("☀️ Coup de boost")
    ctx = _make_context()

    with patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Go !")):
        asyncio.run(bot._mode_flow(update, ctx, "☀️ Coup de boost"))

    call_kwargs = update.message.reply_text.call_args[1]
    assert call_kwargs.get("reply_markup") is PRESENCE_KEYBOARD


def test_all_five_modes_callable(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina")
    ctx = _make_context()

    for mode_key in PRESENCE_MODES:
        update = _make_update(mode_key)
        with patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="OK")):
            asyncio.run(bot._mode_flow(update, ctx, mode_key))
        update.message.reply_text.assert_called_once()


# ---------------------------------------------------------------------------
# 3. handle_message — routing
# ---------------------------------------------------------------------------

def test_handle_message_routes_mode_button_to_mode_flow(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    update = _make_update("🌙 Mot du soir")
    ctx = _make_context()

    with patch.object(bot, "_mode_flow", new=AsyncMock()) as mock_mode, \
         patch.object(bot, "_chat_flow", new=AsyncMock()) as mock_chat:
        asyncio.run(bot.handle_message(update, ctx))

    mock_mode.assert_called_once()
    mock_chat.assert_not_called()


def test_handle_message_routes_free_text_to_chat_flow(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    update = _make_update("j'ai eu une mauvaise journée")
    ctx = _make_context()

    with patch.object(bot, "_mode_flow", new=AsyncMock()) as mock_mode, \
         patch.object(bot, "_chat_flow", new=AsyncMock()) as mock_chat:
        asyncio.run(bot.handle_message(update, ctx))

    mock_chat.assert_called_once()
    mock_mode.assert_not_called()


# ---------------------------------------------------------------------------
# 4. _chat_flow renvoie le clavier
# ---------------------------------------------------------------------------

def test_chat_flow_returns_presence_keyboard(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    update = _make_update("j'ai peur", chat_id=1)
    ctx = _make_context()

    with patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Je suis là.")):
        asyncio.run(bot._chat_flow(update, ctx, "j'ai peur"))

    call_kwargs = update.message.reply_text.call_args[1]
    assert call_kwargs.get("reply_markup") is PRESENCE_KEYBOARD
