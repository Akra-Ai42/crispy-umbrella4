"""db.py — MemoryStore SQLite pour Sophia.

Schéma :
  users   : profil persisté par user_id (prénom, genre, état, crisis_count)
  history : derniers échanges par user_id (role + content, trimmé à max_entries)

Utilisation :
  store = MemoryStore()          # DB_PATH depuis .env ou sophia.db par défaut
  store.get_user(user_id)        # → dict | None
  store.upsert_user(uid, name=..)
  store.get_history(uid)         # → list[{role, content}]
  store.append_history(uid, role, content)
  store.delete_user(uid)         # RGPD — efface tout
"""

import sqlite3
import os

DB_PATH = os.getenv("DB_PATH", "sophia.db")


def init_db(db_path: str = DB_PATH) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id        INTEGER PRIMARY KEY,
                name           TEXT,
                genre          TEXT,
                state          TEXT    DEFAULT 'ASK_NAME',
                crisis_count   INTEGER DEFAULT 0,
                exchange_count INTEGER DEFAULT 0,
                created_at     TEXT    DEFAULT (datetime('now')),
                updated_at     TEXT    DEFAULT (datetime('now'))
            )
        """)
        # Migration douce : ajoute la colonne si elle manque (DB existante)
        try:
            conn.execute("ALTER TABLE users ADD COLUMN exchange_count INTEGER DEFAULT 0")
        except Exception:
            pass
        conn.execute("""
            CREATE TABLE IF NOT EXISTS history (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER NOT NULL,
                role       TEXT    NOT NULL,
                content    TEXT    NOT NULL,
                created_at TEXT    DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(user_id)
            )
        """)
        conn.commit()


class MemoryStore:
    _ALLOWED_USER_FIELDS = {"name", "genre", "state", "crisis_count", "exchange_count"}

    def __init__(self, db_path: str = None):
        self.db_path = db_path or DB_PATH
        init_db(self.db_path)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------------
    # Profil utilisateur
    # ------------------------------------------------------------------

    def get_user(self, user_id: int) -> dict | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
        return dict(row) if row else None

    def upsert_user(self, user_id: int, **fields) -> None:
        safe = {k: v for k, v in fields.items() if k in self._ALLOWED_USER_FIELDS}
        if not safe:
            return
        with self._conn() as conn:
            exists = conn.execute(
                "SELECT 1 FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if exists:
                sets = ", ".join(f"{k} = ?" for k in safe)
                sets += ", updated_at = datetime('now')"
                conn.execute(
                    f"UPDATE users SET {sets} WHERE user_id = ?",
                    (*safe.values(), user_id),
                )
            else:
                cols = "user_id, " + ", ".join(safe.keys())
                placeholders = ", ".join("?" * (1 + len(safe)))
                conn.execute(
                    f"INSERT INTO users ({cols}) VALUES ({placeholders})",
                    (user_id, *safe.values()),
                )
            conn.commit()

    # ------------------------------------------------------------------
    # Historique des échanges
    # ------------------------------------------------------------------

    def get_history(self, user_id: int, limit: int = 10) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT role, content FROM history
                   WHERE user_id = ?
                   ORDER BY id DESC LIMIT ?""",
                (user_id, limit),
            ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def append_history(self, user_id: int, role: str, content: str, max_entries: int = 10) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO history (user_id, role, content) VALUES (?, ?, ?)",
                (user_id, role, content),
            )
            # Garde seulement les max_entries derniers
            conn.execute(
                """DELETE FROM history
                   WHERE user_id = ?
                     AND id NOT IN (
                       SELECT id FROM history
                       WHERE user_id = ?
                       ORDER BY id DESC LIMIT ?
                     )""",
                (user_id, user_id, max_entries),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # RGPD
    # ------------------------------------------------------------------

    def count_history(self, user_id: int) -> int:
        """Retourne le nombre total de messages stockés pour cet utilisateur."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM history WHERE user_id = ?", (user_id,)
            ).fetchone()
        return row["cnt"] if row else 0

    def delete_user(self, user_id: int) -> None:
        """Efface toutes les données d'un utilisateur (commande /oubliemoi)."""
        with self._conn() as conn:
            conn.execute("DELETE FROM history WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
            conn.commit()
