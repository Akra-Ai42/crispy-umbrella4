"""rate_limiter.py — Sliding window rate limiter par utilisateur.

Usage :
  limiter = RateLimiter(max_messages=20, window_seconds=60)
  if not limiter.is_allowed(user_id):
      # trop de messages → répondre doucement et ignorer
"""

from collections import defaultdict, deque
from time import monotonic


class RateLimiter:
    def __init__(self, max_messages: int = 20, window_seconds: int = 60):
        self.max_messages = max_messages
        self.window = window_seconds
        self._timestamps: dict[int, deque] = defaultdict(deque)

    def is_allowed(self, user_id: int) -> bool:
        """Retourne True si le message est accepté, False si la limite est atteinte."""
        now = monotonic()
        q = self._timestamps[user_id]
        # Supprime les timestamps hors fenêtre
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.max_messages:
            return False
        q.append(now)
        return True

    def reset(self, user_id: int) -> None:
        """Remet le compteur à zéro (utile pour les tests)."""
        self._timestamps.pop(user_id, None)
