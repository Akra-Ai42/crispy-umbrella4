"""Tests — Brique 2 : Sécurité de crise (priorité absolue).

Couvre :
- Détection des mots-clés de danger (DANGER_KEYWORDS)
- Mots-clés de sortie de crise (SAFE_KEYWORDS)
- Construction du message de crise (ressources réelles)
- Transition d'état CRISIS → CHATTING via _trigger_emergency
- Rappel des ressources tous les 3 échanges dans _crisis_followup
- Ressources configurables par pays
"""

import re
import sys
import os
import asyncio
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from unittest.mock import AsyncMock, MagicMock, patch
import app as sophia_app
from app import DANGER_KEYWORDS, SAFE_KEYWORDS, CRISIS_RESOURCES, SophiaBot


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _matches_danger(text: str) -> bool:
    return any(re.search(p, text.lower()) for p in DANGER_KEYWORDS)


def _matches_safe(text: str) -> bool:
    return any(re.search(p, text.lower()) for p in SAFE_KEYWORDS)


def _make_bot() -> SophiaBot:
    with patch.object(sophia_app, "TELEGRAM_BOT_TOKEN", "fake:token"), \
         patch.object(sophia_app, "TOGETHER_API_KEY", "fake"), \
         patch("app.Application") as mock_app_cls:
        mock_app = MagicMock()
        mock_app_cls.builder.return_value.token.return_value.build.return_value = mock_app
        bot = SophiaBot()
    return bot


def _make_update(chat_id=1):
    update = MagicMock()
    update.effective_chat.id = chat_id
    update.message.reply_text = AsyncMock()
    return update


def _make_context(name="Lina", genre="F", state="CRISIS", crisis_count=0):
    ctx = MagicMock()
    ctx.user_data = {
        "name": name, "genre": genre, "state": state,
        "crisis_count": crisis_count, "history": []
    }
    ctx.bot.send_chat_action = AsyncMock()
    return ctx


# ---------------------------------------------------------------------------
# 1. Détection des mots-clés de danger
# ---------------------------------------------------------------------------

def test_danger_suicid_root():
    assert _matches_danger("je pense au suicide")
    assert _matches_danger("idées suicidaires")

def test_danger_mourir():
    assert _matches_danger("j'ai envie de mourir")

def test_danger_me_tuer():
    assert _matches_danger("j'ai envie de me tuer")

def test_danger_finir_ma_vie():
    assert _matches_danger("je veux finir ma vie")

def test_danger_en_finir():
    assert _matches_danger("j'ai envie d'en finir")

def test_danger_overdose():
    assert _matches_danger("je pense à une overdose")

def test_danger_me_blesser():
    assert _matches_danger("j'ai envie de me blesser")

def test_danger_me_faire_du_mal():
    assert _matches_danger("j'ai envie de me faire du mal")

def test_danger_innocuous_message():
    assert not _matches_danger("je vais bien, merci")

def test_danger_innocuous_mouvement():
    assert not _matches_danger("on fait du mouvement")

def test_danger_case_insensitive():
    assert _matches_danger("SUICID")
    assert _matches_danger("Mourir")


# ---------------------------------------------------------------------------
# 2. Mots-clés de sortie de crise
# ---------------------------------------------------------------------------

def test_safe_je_vais_mieux():
    assert _matches_safe("je vais mieux maintenant")

def test_safe_ca_va_mieux():
    assert _matches_safe("ça va mieux")

def test_safe_je_suis_ok():
    assert _matches_safe("je suis ok")

def test_safe_cest_ok():
    assert _matches_safe("c'est ok")

def test_safe_en_securite():
    assert _matches_safe("je suis en sécurité")

def test_safe_j_ai_appele():
    assert _matches_safe("j'ai appelé le 3114")

def test_safe_negative():
    assert not _matches_safe("je ne vais pas bien du tout")


# ---------------------------------------------------------------------------
# 3. Message de crise — ressources réelles
# ---------------------------------------------------------------------------

def test_crisis_msg_fr_contains_3114():
    bot = _make_bot()
    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"):
        msg = bot._build_crisis_message("Lina")
    assert "3114" in msg

def test_crisis_msg_fr_contains_samu():
    bot = _make_bot()
    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"):
        msg = bot._build_crisis_message("Lina")
    assert "15" in msg

def test_crisis_msg_be_line():
    bot = _make_bot()
    with patch.object(sophia_app, "CRISIS_COUNTRY", "BE"):
        msg = bot._build_crisis_message("Sam")
    assert "0800 32 123" in msg

def test_crisis_msg_ch_143():
    bot = _make_bot()
    with patch.object(sophia_app, "CRISIS_COUNTRY", "CH"):
        msg = bot._build_crisis_message("Alex")
    assert "143" in msg

def test_crisis_msg_ma_141():
    bot = _make_bot()
    with patch.object(sophia_app, "CRISIS_COUNTRY", "MA"):
        msg = bot._build_crisis_message("Youssef")
    assert "141" in msg

def test_crisis_msg_unknown_country_fallback_fr():
    bot = _make_bot()
    with patch.object(sophia_app, "CRISIS_COUNTRY", "XX"):
        msg = bot._build_crisis_message("toi")
    assert "3114" in msg

def test_crisis_msg_mentions_ia():
    bot = _make_bot()
    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"):
        msg = bot._build_crisis_message("Lina")
    assert "IA" in msg or "ia" in msg.lower()

def test_crisis_msg_asks_safety():
    bot = _make_bot()
    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"):
        msg = bot._build_crisis_message("Lina")
    assert "sécurité" in msg.lower()


# ---------------------------------------------------------------------------
# 4. _trigger_emergency — état et message
# ---------------------------------------------------------------------------

def test_trigger_emergency_sets_crisis_state():
    bot = _make_bot()
    update = _make_update()
    ctx = _make_context(state="CHATTING")

    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"):
        asyncio.run(bot._trigger_emergency(update, ctx))

    assert ctx.user_data["state"] == "CRISIS"

def test_trigger_emergency_initializes_count():
    bot = _make_bot()
    update = _make_update()
    ctx = _make_context()
    del ctx.user_data["crisis_count"]

    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"):
        asyncio.run(bot._trigger_emergency(update, ctx))

    assert ctx.user_data["crisis_count"] == 0

def test_trigger_emergency_reply_contains_3114():
    bot = _make_bot()
    update = _make_update()
    ctx = _make_context()

    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"):
        asyncio.run(bot._trigger_emergency(update, ctx))

    call_text = update.message.reply_text.call_args[0][0]
    assert "3114" in call_text


# ---------------------------------------------------------------------------
# 5. _crisis_followup — transitions et rappel ressources
# ---------------------------------------------------------------------------

def test_followup_safe_keyword_exits_crisis():
    bot = _make_bot()
    update = _make_update()
    ctx = _make_context(crisis_count=1)

    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"):
        asyncio.run(bot._crisis_followup(update, ctx, "je vais mieux"))

    assert ctx.user_data["state"] == "CHATTING"
    assert "crisis_count" not in ctx.user_data

def test_followup_safe_keyword_warm_reply():
    bot = _make_bot()
    update = _make_update()
    ctx = _make_context(crisis_count=1)

    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"):
        asyncio.run(bot._crisis_followup(update, ctx, "je suis ok"))

    update.message.reply_text.assert_called_once()
    reply = update.message.reply_text.call_args[0][0]
    assert "soulagée" in reply or "reste" in reply

def test_followup_third_exchange_repeats_resources():
    bot = _make_bot()
    update = _make_update()
    # crisis_count=2 → après +1 = 3 → rappel des ressources
    ctx = _make_context(crisis_count=2)

    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"):
        asyncio.run(bot._crisis_followup(update, ctx, "je ne sais pas"))

    reply = update.message.reply_text.call_args[0][0]
    assert "3114" in reply

def test_followup_normal_exchange_calls_llm():
    bot = _make_bot()
    update = _make_update()
    ctx = _make_context(crisis_count=1)

    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"), \
         patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Je suis là.")):
        asyncio.run(bot._crisis_followup(update, ctx, "je me sens perdu"))

    update.message.reply_text.assert_called_once_with("Je suis là.")

def test_followup_state_remains_crisis_without_safe_keyword():
    bot = _make_bot()
    update = _make_update()
    ctx = _make_context(crisis_count=1)

    with patch.object(sophia_app, "CRISIS_COUNTRY", "FR"), \
         patch.object(bot.brain, "generate_response", new=AsyncMock(return_value="Je suis là.")):
        asyncio.run(bot._crisis_followup(update, ctx, "tout va mal"))

    assert ctx.user_data["state"] == "CRISIS"
