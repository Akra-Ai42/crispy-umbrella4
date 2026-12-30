"""Tests — Brique 5 : Voix ElevenLabs (TTSPort + _send_voice + intégration modes).

Couvre :
- NullTTS retourne None sans planter
- ElevenLabsTTS appelle l API avec les bons paramètres
- ElevenLabsTTS retourne None sur erreur HTTP ou réseau (graceful fallback)
- build_tts retourne ElevenLabsTTS si configuré, NullTTS sinon
- _send_voice envoie send_voice quand audio disponible
- _send_voice silencieux si TTS retourne None
- _send_voice silencieux si send_voice plante (ne crashe pas le bot)
- _mode_flow envoie la voix pour Souffle et Mot du soir
- _mode_flow n envoie PAS la voix pour les autres modes
"""

import sys
import os
import asyncio
import pytest
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app as sophia_app
from app import VOICE_MODES, PRESENCE_MODES, SophiaBot
from tts import NullTTS, ElevenLabsTTS, build_tts
from db import MemoryStore


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_bot(tmp_path, tts_instance=None):
    store = MemoryStore(db_path=str(tmp_path / "test.db"))
    tts = tts_instance or NullTTS()
    with patch.object(sophia_app, "TELEGRAM_BOT_TOKEN", "fake:token"), \
         patch.object(sophia_app, "TOGETHER_API_KEY", "fake"), \
         patch("app.Application") as mock_app_cls, \
         patch("app.MemoryStore", return_value=store), \
         patch("app.build_tts", return_value=tts):
        mock_app = MagicMock()
        mock_app_cls.builder.return_value.token.return_value.build.return_value = mock_app
        bot = SophiaBot()
    bot.store = store
    bot.tts = tts
    return bot


def _make_context(name="Lina", genre="F"):
    ctx = MagicMock()
    ctx.user_data = {"name": name, "genre": genre, "state": "CHATTING", "_loaded": True}
    ctx.bot.send_chat_action = AsyncMock()
    ctx.bot.send_voice = AsyncMock()
    return ctx


def _make_update(text, chat_id=1):
    update = MagicMock()
    update.effective_chat.id = chat_id
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


# ---------------------------------------------------------------------------
# 1. TTSPort — NullTTS
# ---------------------------------------------------------------------------

def test_null_tts_returns_none():
    tts = NullTTS()
    result = asyncio.run(tts.synthesize("bonjour"))
    assert result is None


# ---------------------------------------------------------------------------
# 2. ElevenLabsTTS — appel HTTP
# ---------------------------------------------------------------------------

def test_elevenlabs_tts_calls_correct_url():
    tts = ElevenLabsTTS(api_key="key123", voice_id="voice456")
    fake_response = MagicMock()
    fake_response.status_code = 200
    fake_response.content = b"fake_mp3_bytes"

    with patch("tts.httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=fake_response)
        mock_client_cls.return_value = mock_client

        result = asyncio.run(tts.synthesize("Respire doucement."))

    assert result == b"fake_mp3_bytes"
    call_kwargs = mock_client.post.call_args
    assert "voice456" in call_kwargs[0][0]  # URL contient voice_id


def test_elevenlabs_tts_sends_correct_model():
    tts = ElevenLabsTTS(api_key="key", voice_id="v1", model_id="eleven_multilingual_v2")
    fake_response = MagicMock()
    fake_response.status_code = 200
    fake_response.content = b"audio"

    with patch("tts.httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=fake_response)
        mock_client_cls.return_value = mock_client

        asyncio.run(tts.synthesize("test"))

    payload = mock_client.post.call_args[1]["json"]
    assert payload["model_id"] == "eleven_multilingual_v2"
    assert "voice_settings" in payload


def test_elevenlabs_tts_returns_none_on_http_error():
    tts = ElevenLabsTTS(api_key="key", voice_id="v1")
    fake_response = MagicMock()
    fake_response.status_code = 401
    fake_response.text = "Unauthorized"

    with patch("tts.httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(return_value=fake_response)
        mock_client_cls.return_value = mock_client

        result = asyncio.run(tts.synthesize("test"))

    assert result is None


def test_elevenlabs_tts_returns_none_on_network_error():
    tts = ElevenLabsTTS(api_key="key", voice_id="v1")

    with patch("tts.httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(side_effect=Exception("network down"))
        mock_client_cls.return_value = mock_client

        result = asyncio.run(tts.synthesize("test"))

    assert result is None


# ---------------------------------------------------------------------------
# 3. build_tts factory
# ---------------------------------------------------------------------------

def test_build_tts_returns_elevenlabs_when_configured():
    tts = build_tts("key123", "voice456")
    assert isinstance(tts, ElevenLabsTTS)


def test_build_tts_returns_null_when_no_key():
    tts = build_tts(None, "voice456")
    assert isinstance(tts, NullTTS)


def test_build_tts_returns_null_when_no_voice():
    tts = build_tts("key123", None)
    assert isinstance(tts, NullTTS)


def test_build_tts_returns_null_when_both_missing():
    tts = build_tts(None, None)
    assert isinstance(tts, NullTTS)


# ---------------------------------------------------------------------------
# 4. _send_voice — comportement
# ---------------------------------------------------------------------------

def test_send_voice_sends_when_audio_available(tmp_path):
    bot = _make_bot(tmp_path)
    bot.tts = AsyncMock()
    bot.tts.synthesize = AsyncMock(return_value=b"mp3bytes")
    ctx = _make_context()

    asyncio.run(bot._send_voice(ctx, chat_id=1, text="Bonne nuit."))

    ctx.bot.send_voice.assert_called_once()
    # Vérifie que BytesIO(b"mp3bytes") est passé
    voice_arg = ctx.bot.send_voice.call_args[1].get("voice") or ctx.bot.send_voice.call_args[0][1]
    assert isinstance(voice_arg, BytesIO)


def test_send_voice_silent_when_tts_returns_none(tmp_path):
    bot = _make_bot(tmp_path, tts_instance=NullTTS())
    ctx = _make_context()

    asyncio.run(bot._send_voice(ctx, chat_id=1, text="Bonne nuit."))

    ctx.bot.send_voice.assert_not_called()


def test_send_voice_silent_on_send_error(tmp_path):
    bot = _make_bot(tmp_path)
    bot.tts = AsyncMock()
    bot.tts.synthesize = AsyncMock(return_value=b"mp3bytes")
    ctx = _make_context()
    ctx.bot.send_voice = AsyncMock(side_effect=Exception("telegram error"))

    # Ne doit pas planter
    asyncio.run(bot._send_voice(ctx, chat_id=1, text="test"))


# ---------------------------------------------------------------------------
# 5. VOICE_MODES — configuration
# ---------------------------------------------------------------------------

def test_voice_modes_contains_souffle_and_mot_du_soir():
    assert "🌬️ Souffle" in VOICE_MODES
    assert "🌙 Mot du soir" in VOICE_MODES


def test_voice_modes_does_not_contain_other_modes():
    non_voice = {"🫂 Vider son sac", "☀️ Coup de boost", "🎉 Fierté"}
    assert non_voice.isdisjoint(VOICE_MODES)


# ---------------------------------------------------------------------------
# 6. _mode_flow — intégration voix
# ---------------------------------------------------------------------------

def test_mode_flow_sends_voice_for_souffle(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    bot.tts = AsyncMock()
    bot.tts.synthesize = AsyncMock(return_value=b"audio")
    update = _make_update("🌬️ Souffle")
    ctx = _make_context()

    with patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Respire.")), \
         patch.object(bot, "_send_voice", new=AsyncMock()) as mock_voice:
        asyncio.run(bot._mode_flow(update, ctx, "🌬️ Souffle"))

    mock_voice.assert_called_once()
    assert mock_voice.call_args[0][2] == "Respire."  # texte passé


def test_mode_flow_sends_voice_for_mot_du_soir(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    update = _make_update("🌙 Mot du soir")
    ctx = _make_context()

    with patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Bonne nuit.")), \
         patch.object(bot, "_send_voice", new=AsyncMock()) as mock_voice:
        asyncio.run(bot._mode_flow(update, ctx, "🌙 Mot du soir"))

    mock_voice.assert_called_once()


def test_mode_flow_no_voice_for_boost(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    update = _make_update("☀️ Coup de boost")
    ctx = _make_context()

    with patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Go !")), \
         patch.object(bot, "_send_voice", new=AsyncMock()) as mock_voice:
        asyncio.run(bot._mode_flow(update, ctx, "☀️ Coup de boost"))

    mock_voice.assert_not_called()


def test_mode_flow_no_voice_for_vider_sac(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina")
    update = _make_update("🫂 Vider son sac")
    ctx = _make_context()

    with patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Je t'écoute.")), \
         patch.object(bot, "_send_voice", new=AsyncMock()) as mock_voice:
        asyncio.run(bot._mode_flow(update, ctx, "🫂 Vider son sac"))

    mock_voice.assert_not_called()


def test_mode_flow_no_voice_for_fierte(tmp_path):
    bot = _make_bot(tmp_path)
    bot.store.upsert_user(1, name="Lina")
    update = _make_update("🎉 Fierté")
    ctx = _make_context()

    with patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Super !")), \
         patch.object(bot, "_send_voice", new=AsyncMock()) as mock_voice:
        asyncio.run(bot._mode_flow(update, ctx, "🎉 Fierté"))

    mock_voice.assert_not_called()
