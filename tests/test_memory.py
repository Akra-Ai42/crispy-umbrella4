"""Tests — Brique 3 : Mémoire persistée (MemoryStore SQLite).

Couvre :
- Création et restauration du profil utilisateur
- Mise à jour des champs (upsert)
- Historique : ajout, lecture, trim automatique
- Suppression RGPD (delete_user)
- Champs non-autorisés ignorés (sécurité)
- Restauration d'état après redémarrage simulé (_load_user)
"""

import sys
import os
import tempfile
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from unittest.mock import MagicMock, patch
from db import MemoryStore
import app as sophia_app
from app import SophiaBot


# ---------------------------------------------------------------------------
# Fixture : DB temporaire par test (isolation)
# ---------------------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    return MemoryStore(db_path=str(tmp_path / "test.db"))


def _make_bot(store_instance):
    with patch.object(sophia_app, "TELEGRAM_BOT_TOKEN", "fake:token"), \
         patch.object(sophia_app, "TOGETHER_API_KEY", "fake"), \
         patch("app.Application") as mock_app_cls, \
         patch("app.MemoryStore", return_value=store_instance):
        mock_app = MagicMock()
        mock_app_cls.builder.return_value.token.return_value.build.return_value = mock_app
        bot = SophiaBot()
    return bot


# ---------------------------------------------------------------------------
# 1. get_user / upsert_user
# ---------------------------------------------------------------------------

def test_get_user_unknown_returns_none(store):
    assert store.get_user(999) is None


def test_upsert_then_get(store):
    store.upsert_user(1, name="Lina", genre="F", state="CHATTING")
    user = store.get_user(1)
    assert user["name"] == "Lina"
    assert user["genre"] == "F"
    assert user["state"] == "CHATTING"


def test_upsert_update_existing(store):
    store.upsert_user(1, name="Lina", state="ASK_GENDER")
    store.upsert_user(1, state="CHATTING")
    assert store.get_user(1)["state"] == "CHATTING"
    assert store.get_user(1)["name"] == "Lina"  # inchangé


def test_upsert_ignores_forbidden_fields(store):
    store.upsert_user(1, name="Lina", admin=True, password="secret")
    user = store.get_user(1)
    assert "admin" not in user
    assert "password" not in user


def test_upsert_empty_fields_no_crash(store):
    store.upsert_user(1)  # aucun champ → ne plante pas


def test_crisis_count_persisted(store):
    store.upsert_user(1, name="Sam", state="CRISIS", crisis_count=3)
    assert store.get_user(1)["crisis_count"] == 3


# ---------------------------------------------------------------------------
# 2. get_history / append_history
# ---------------------------------------------------------------------------

def test_history_empty_at_start(store):
    assert store.get_history(42) == []


def test_append_and_read_history(store):
    store.upsert_user(1, name="Lina")
    store.append_history(1, "user", "Salut")
    store.append_history(1, "assistant", "Coucou ❤️")
    h = store.get_history(1)
    assert h == [
        {"role": "user", "content": "Salut"},
        {"role": "assistant", "content": "Coucou ❤️"},
    ]


def test_history_chronological_order(store):
    store.upsert_user(1, name="Lina")
    for i in range(4):
        store.append_history(1, "user", f"msg{i}")
    h = store.get_history(1)
    assert [e["content"] for e in h] == ["msg0", "msg1", "msg2", "msg3"]


def test_history_trimmed_to_max_entries(store):
    store.upsert_user(1, name="Lina")
    for i in range(15):
        store.append_history(1, "user", f"msg{i}", max_entries=10)
    h = store.get_history(1, limit=20)
    assert len(h) == 10
    # Les 10 derniers
    assert h[-1]["content"] == "msg14"
    assert h[0]["content"] == "msg5"


def test_history_limit_parameter(store):
    store.upsert_user(1, name="Lina")
    for i in range(8):
        store.append_history(1, "user", f"msg{i}")
    h = store.get_history(1, limit=4)
    assert len(h) == 4
    assert h[-1]["content"] == "msg7"


def test_history_isolated_between_users(store):
    store.upsert_user(1, name="Lina")
    store.upsert_user(2, name="Sam")
    store.append_history(1, "user", "message de Lina")
    store.append_history(2, "user", "message de Sam")
    assert store.get_history(1)[0]["content"] == "message de Lina"
    assert store.get_history(2)[0]["content"] == "message de Sam"


# ---------------------------------------------------------------------------
# 3. delete_user (RGPD)
# ---------------------------------------------------------------------------

def test_delete_user_removes_profile(store):
    store.upsert_user(1, name="Lina")
    store.delete_user(1)
    assert store.get_user(1) is None


def test_delete_user_removes_history(store):
    store.upsert_user(1, name="Lina")
    store.append_history(1, "user", "secret")
    store.delete_user(1)
    assert store.get_history(1) == []


def test_delete_nonexistent_user_no_crash(store):
    store.delete_user(999)  # ne plante pas


# ---------------------------------------------------------------------------
# 4. Restauration d'état après redémarrage (_load_user)
# ---------------------------------------------------------------------------

def test_load_user_restores_profile(store):
    store.upsert_user(42, name="Youssef", genre="M", state="CHATTING", crisis_count=0)
    bot = _make_bot(store)

    ctx = MagicMock()
    ctx.user_data = {}

    bot._load_user(42, ctx)

    assert ctx.user_data["name"] == "Youssef"
    assert ctx.user_data["genre"] == "M"
    assert ctx.user_data["state"] == "CHATTING"
    assert ctx.user_data["_loaded"] is True


def test_load_user_unknown_does_not_crash(store):
    bot = _make_bot(store)
    ctx = MagicMock()
    ctx.user_data = {}
    bot._load_user(999, ctx)
    assert ctx.user_data.get("_loaded") is True
    assert ctx.user_data.get("name") is None


def test_load_user_skips_if_already_loaded(store):
    store.upsert_user(1, name="Lina")
    bot = _make_bot(store)
    ctx = MagicMock()
    ctx.user_data = {"_loaded": True, "name": "Override"}

    bot._load_user(1, ctx)

    # Ne doit pas écraser la valeur déjà en RAM
    assert ctx.user_data["name"] == "Override"


def test_crisis_state_persisted_across_restart(store):
    """Simule un redémarrage pendant un état CRISIS."""
    store.upsert_user(5, name="Alex", genre="N", state="CRISIS", crisis_count=2)
    bot = _make_bot(store)
    ctx = MagicMock()
    ctx.user_data = {}

    bot._load_user(5, ctx)

    assert ctx.user_data["state"] == "CRISIS"
    assert ctx.user_data["crisis_count"] == 2
