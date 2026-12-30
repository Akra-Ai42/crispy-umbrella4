"""tts.py — Interface TTSPort + implémentation ElevenLabs.

TTSPort  : interface abstraite (pour brancher une voix GPU interne plus tard).
ElevenLabsTTS : implémentation via l API ElevenLabs.
NullTTS  : fallback silencieux quand TTS non configuré (aucun plantage).

Usage dans .env :
  ELEVENLABS_API_KEY=sk-...
  ELEVENLABS_VOICE_ID=<voice_id>
  ELEVENLABS_MODEL_ID=eleven_multilingual_v2  (optionnel)
"""

import httpx
import logging
from abc import ABC, abstractmethod

logger = logging.getLogger("sophia.tts")

ELEVENLABS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
DEFAULT_MODEL = "eleven_multilingual_v2"


class TTSPort(ABC):
    """Interface abstraite — permet de remplacer ElevenLabs par un GPU interne."""

    @abstractmethod
    async def synthesize(self, text: str) -> bytes | None:
        """Retourne des bytes MP3, ou None si indisponible."""
        ...


class NullTTS(TTSPort):
    """Fallback sans audio — utilisé quand les clés ne sont pas configurées."""

    async def synthesize(self, text: str) -> bytes | None:
        return None


class ElevenLabsTTS(TTSPort):
    def __init__(self, api_key: str, voice_id: str, model_id: str = DEFAULT_MODEL):
        self.api_key = api_key
        self.voice_id = voice_id
        self.model_id = model_id

    async def synthesize(self, text: str) -> bytes | None:
        url = ELEVENLABS_URL.format(voice_id=self.voice_id)
        headers = {
            "xi-api-key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }
        payload = {
            "text": text,
            "model_id": self.model_id,
            "voice_settings": {
                "stability": 0.55,
                "similarity_boost": 0.75,
                "style": 0.0,
                "use_speaker_boost": True,
            },
        }
        async with httpx.AsyncClient() as client:
            try:
                r = await client.post(url, json=payload, headers=headers, timeout=20.0)
                if r.status_code == 200:
                    logger.info(f"🎙️ TTS généré ({len(r.content)} bytes)")
                    return r.content
                logger.error(f"ElevenLabs HTTP {r.status_code}: {r.text[:200]}")
            except Exception as e:
                logger.error(f"ElevenLabs TTS erreur: {e}")
        return None


def build_tts(api_key: str | None, voice_id: str | None, model_id: str = DEFAULT_MODEL) -> TTSPort:
    """Factory — retourne ElevenLabsTTS si configuré, NullTTS sinon."""
    if api_key and voice_id:
        return ElevenLabsTTS(api_key, voice_id, model_id)
    logger.warning("⚠️ TTS non configuré (ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID manquants) — mode silencieux")
    return NullTTS()
