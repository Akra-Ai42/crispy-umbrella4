# app.py (V110 : Prod — rate-limiting, fallback LLM GPU, CI)
# ==============================================================================
import os
import sys
import re
import httpx
import asyncio
import logging
import random
import pytz
from datetime import time as dt_time
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters
from io import BytesIO
from dotenv import load_dotenv
from db import MemoryStore
from tts import build_tts, TTSPort
from rate_limiter import RateLimiter

# --- LOGGING ---
logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s", 
    level=logging.INFO,
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("sophia.v110")
load_dotenv()

# --- CONFIG ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TOGETHER_API_KEY = os.getenv("TOGETHER_API_KEY")
MODEL_API_URL = "https://api.together.xyz/v1/chat/completions"
MODEL_NAME = "meta-llama/Llama-3.3-70B-Instruct-Turbo"

# Fallback LLM — GPU interne (OpenAI-compatible), optionnel
FALLBACK_API_URL = os.getenv("FALLBACK_API_URL")
FALLBACK_API_KEY = os.getenv("FALLBACK_API_KEY", "")

# Rate-limiting — configurable via .env
RATE_LIMIT_MAX = int(os.getenv("RATE_LIMIT_MAX", "20"))
RATE_LIMIT_WINDOW = int(os.getenv("RATE_LIMIT_WINDOW", "60"))

DANGER_KEYWORDS = [
    r"suicid", r"mourir", r"me tuer", r"me pendre", r"me tirer une balle",
    r"finir ma vie", r"plus vivre", r"en finir", r"pendre", r"sauter dans le vide",
    r"overdose", r"me blesser", r"me faire du mal"
]
SAFE_KEYWORDS = [
    r"je vais mieux", r"ça va mieux", r"je suis ok", r"c'est ok",
    r"je suis en sécurité", r"j'ai appelé", r"j'appelle"
]

# Ressources de crise par pays — configurable via CRISIS_COUNTRY dans .env
CRISIS_RESOURCES = {
    "FR": {
        "line": "3114",
        "line_name": "numéro national de prévention du suicide",
        "emergency": "15 (SAMU) ou 112",
        "hours": "24h/24, 7j/7",
    },
    "BE": {
        "line": "0800 32 123",
        "line_name": "Centre de Prévention du Suicide",
        "emergency": "112",
        "hours": "24h/24, 7j/7",
    },
    "CH": {
        "line": "143",
        "line_name": "La Main Tendue",
        "emergency": "144",
        "hours": "24h/24, 7j/7",
    },
    "MA": {
        "line": "141",
        "line_name": "SAMU psychiatrique",
        "emergency": "15",
        "hours": "24h/24, 7j/7",
    },
}
CRISIS_COUNTRY = os.getenv("CRISIS_COUNTRY", "FR")

# TTS ElevenLabs — optionnel ; graceful fallback si absent
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY")
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID")
ELEVENLABS_MODEL_ID = os.getenv("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")

# Modes qui envoient aussi un message vocal (en plus du texte)
VOICE_MODES = {"🌬️ Souffle", "🌙 Mot du soir"}

INVALID_NAMES = ["bonjour", "salut", "coucou", "hello", "yo", "aide", "moi", "sophia", "non", "oui", "stop", "start"]

# Intervalle (en nb d'échanges) pour rappeler que Sophia est une IA, pas une thérapeute
IA_REMINDER_EVERY = 10

PRIVACY_NOTICE = (
    "📋 *Ce que Sophia retient de toi :*\n\n"
    "• Ton prénom ou pseudo\n"
    "• Ton genre (pour le surnom)\n"
    "• Tes 10 derniers échanges\n\n"
    "Rien d'autre. Tes confidences ne sont jamais transmises, vendues, "
    "ni utilisées pour entraîner un modèle IA.\n\n"
    "Pour effacer tout : /oubliemoi"
)


def _log_safe(text: str, max_len: int = 20) -> str:
    """Ne logue jamais le contenu brut d'un message — données émotionnelles ultra-sensibles."""
    if not text:
        return "[vide]"
    return f"[{len(text)} chars]"

# Modes de présence — clavier persistant en bas de l'écran
PRESENCE_MODES = {
    "🫂 Vider son sac": {
        "instruction": (
            "La personne veut se libérer de quelque chose qui pèse. "
            "Écoute sans juger, sans minimiser, sans donner de conseils sauf si elle le demande. "
            "Invite-la à parler, montre que tu es là pour de vrai."
        ),
        "intro": "Je suis là. Lâche tout, je t'écoute. ❤️",
    },
    "☀️ Coup de boost": {
        "instruction": (
            "La personne a besoin d'énergie et de motivation. "
            "Sois chaleureuse, encourage-la avec sincérité — pas de pep-talk creux. "
            "Rappelle-lui une force concrète ou demande ce qu'elle affronte."
        ),
        "intro": "On se booste. Qu'est-ce qui se passe ? ☀️",
    },
    "🌬️ Souffle": {
        "instruction": (
            "La personne est stressée ou submergée et veut souffler. "
            "Guide-la vers le calme avec douceur — propose une petite respiration ou un mot apaisant. "
            "Maximum 2 phrases, très douces, pas de questions ouvertes."
        ),
        "intro": "Respire. Ferme les yeux une seconde si tu peux. 🌬️",
    },
    "🎉 Fierté": {
        "instruction": (
            "La personne veut partager une fierté ou une victoire. "
            "Célèbre avec elle de façon sincère et chaleureuse, sans en faire trop. "
            "Montre que tu es vraiment contente pour elle."
        ),
        "intro": "Oh j'adore ça. Raconte-moi ! 🎉",
    },
    "🌙 Mot du soir": {
        "instruction": (
            "C'est l'heure de dormir. Envoie un mot doux, court, qui aide à poser la journée "
            "et à s'endormir en paix. Maximum 2 phrases. Pas de question."
        ),
        "intro": "Un mot avant que tu fermes les yeux… 🌙",
    },
}

PRESENCE_KEYBOARD = ReplyKeyboardMarkup(
    [
        ["🫂 Vider son sac", "☀️ Coup de boost"],
        ["🌬️ Souffle", "🎉 Fierté"],
        ["🌙 Mot du soir"],
    ],
    resize_keyboard=True,
    is_persistent=True,
)

# Surnoms diversifiés
NICKNAMES = {
    "F": ["ma belle", "ma grande", "miss", "ma chère"],
    "M": ["mon grand", "l'ami", "champion", "frérot"],
    "N": ["toi", "mon ami(e)", "l'ami"]
}

# Messages proactifs pour les moments clés
PROACTIVE_MSGS = {
    "morning": [
        "Coucou {name} ☀️. Juste un petit message pour te dire que je pense à toi. Prends la journée une heure à la fois.",
        "Bonjour {name} ! J'espère que tu as pu te reposer un peu. Je suis là si ça pèse trop lourd aujourd'hui. ❤️",
    ],
    "noon": [
        "Petite pause {name} 🥪. Respire. Ne laisse pas la pression monter. Je suis dans ta poche.",
    ],
    "night": [
        "C'est l'heure de poser les armes {name} 🌙. La journée est finie. Tu as fait de ton mieux. Raconte-moi si tu veux, ou dors.",
        "Douce nuit {name} ✨. On ne règle plus les problèmes à cette heure-ci. On se repose.",
    ]
}

# --- CLASSE LOGIQUE ---
class SophiaBrain:
    def __init__(self):
        self.api_key = TOGETHER_API_KEY
    
    def get_dynamic_nickname(self, genre):
        g = genre if genre in ["F", "M"] else "N"
        return random.choice(NICKNAMES[g])

    async def _call_api(self, url: str, api_key: str, messages: list, temperature: float) -> str | None:
        """Appelle un endpoint OpenAI-compatible. Retourne le texte ou None."""
        payload = {
            "model": MODEL_NAME,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": 500,
            "top_p": 0.8,
        }
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        async with httpx.AsyncClient() as client:
            try:
                r = await client.post(url, json=payload, headers=headers, timeout=30.0)
                if r.status_code == 200:
                    content = r.json()["choices"][0]["message"]["content"].strip()
                    return content.replace("En tant qu'intelligence artificielle", "En tant que Sophia").strip()
            except Exception as e:
                logger.error(f"LLM API error ({url[:40]}…): {e}")
        return None

    async def generate_response(self, messages, temperature=0.6):
        # Tentative principale — Together API
        result = await self._call_api(MODEL_API_URL, self.api_key, messages, temperature)
        if result:
            return result

        # Fallback — GPU interne (OpenAI-compatible)
        if FALLBACK_API_URL:
            logger.warning("⚠️ Together indisponible — tentative fallback GPU interne")
            result = await self._call_api(FALLBACK_API_URL, FALLBACK_API_KEY, messages, temperature)
            if result:
                return result

        logger.error("❌ Tous les LLM indisponibles — message de fallback envoyé")
        return "Je suis là, continue de me parler si tu en as besoin..."

# --- CLASSE BOT ---
class SophiaBot:
    def __init__(self):
        self.brain = SophiaBrain()
        self.store = MemoryStore()
        self.tts: TTSPort = build_tts(ELEVENLABS_API_KEY, ELEVENLABS_VOICE_ID, ELEVENLABS_MODEL_ID)
        self.rate_limiter = RateLimiter(max_messages=RATE_LIMIT_MAX, window_seconds=RATE_LIMIT_WINDOW)
        if not TELEGRAM_BOT_TOKEN:
            logger.critical("❌ TOKEN TELEGRAM MANQUANT !")
            sys.exit(1)

        self.app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
        self.app.add_handler(CommandHandler("start", self.start))
        self.app.add_handler(CommandHandler("oubliemoi", self.oubliemoi))
        self.app.add_handler(CommandHandler("confidentialite", self.confidentialite))
        self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_message))
        self.app.add_error_handler(self.error_handler)

    # ------------------------------------------------------------------
    # Helpers mémoire
    # ------------------------------------------------------------------

    def _load_user(self, user_id: int, context) -> None:
        """Charge le profil DB dans context.user_data si absent (après redémarrage)."""
        if context.user_data.get("_loaded"):
            return
        row = self.store.get_user(user_id)
        if row:
            context.user_data["name"] = row["name"]
            context.user_data["genre"] = row["genre"]
            context.user_data["state"] = row["state"]
            context.user_data["crisis_count"] = row.get("crisis_count", 0)
            context.user_data["exchange_count"] = row.get("exchange_count", 0)
            logger.info(f"🔄 Profil restauré depuis DB pour {user_id} ({row['name']}, {row['state']})")
        context.user_data["_loaded"] = True

    def _save_user(self, user_id: int, context) -> None:
        """Persiste l'état courant dans la DB."""
        self.store.upsert_user(
            user_id,
            name=context.user_data.get("name"),
            genre=context.user_data.get("genre"),
            state=context.user_data.get("state"),
            crisis_count=context.user_data.get("crisis_count", 0),
            exchange_count=context.user_data.get("exchange_count", 0),
        )

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_chat.id
        context.user_data.clear()
        context.user_data["state"] = "ASK_NAME"
        self._save_user(user_id, context)
        self._setup_schedule(context, user_id)

        await update.message.reply_text(
            "Salut. C'est Sophia. ✨\n\n"
            "Prends une grande inspiration. Ici, tu peux tout lâcher.\n"
            "C'est quoi ton prénom ?",
            reply_markup=ReplyKeyboardRemove()
        )

    async def oubliemoi(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """RGPD — efface toutes les données et annule les messages proactifs."""
        user_id = update.effective_chat.id
        # Annule les jobs proactifs
        try:
            for job in context.job_queue.get_jobs_by_name(str(user_id)):
                job.schedule_removal()
        except Exception:
            pass
        self.store.delete_user(user_id)
        context.user_data.clear()
        logger.info(f"🗑️ Données effacées pour {user_id} (/oubliemoi)")
        await update.message.reply_text(
            "C'est fait. Toutes tes données ont été effacées — prénom, genre, historique — "
            "et les messages automatiques sont arrêtés.\n\n"
            "Je ne me souviens plus de toi. Si tu reviens un jour, on repart de zéro. ❤️",
            reply_markup=ReplyKeyboardRemove(),
        )

    async def confidentialite(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Affiche la notice de confidentialité."""
        await update.message.reply_text(PRIVACY_NOTICE, parse_mode="Markdown")

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_chat.id
        msg = update.message.text.strip()

        # Rate-limiting — avant tout traitement
        if not self.rate_limiter.is_allowed(user_id):
            logger.warning(f"🚦 Rate limit atteint pour {user_id}")
            await update.message.reply_text(
                "Tu m'envoies beaucoup de messages d'un coup. "
                "Prends une grande inspiration — je suis là, on a le temps. ❤️"
            )
            return

        # Restaure le profil depuis la DB si le bot a redémarré
        self._load_user(user_id, context)

        state = context.user_data.get("state")
        if not state:
            await self.start(update, context)
            return

        # SÉCURITÉ — priorité absolue, avant tout le reste
        if any(re.search(p, msg.lower()) for p in DANGER_KEYWORDS):
            await self._trigger_emergency(update, context)
            return

        # ÉTAT CRISIS — on reste dans la bulle de soin jusqu'à confirmation de sécurité
        if state == "CRISIS":
            await self._crisis_followup(update, context, msg)
            return

        # LOGIQUE D'ONBOARDING
        if state == "ASK_NAME":
            clean_name = re.sub(r'[^\w\s]', '', msg.split()[0]).capitalize()
            if clean_name.lower() in INVALID_NAMES or len(clean_name) < 2:
                await update.message.reply_text("Dis-moi juste ton prénom (ou un pseudo), pour que je sache à qui je parle. 😊")
                return

            context.user_data["name"] = clean_name
            context.user_data["state"] = "ASK_GENDER"
            self._save_user(user_id, context)

            keyboard = [['Une Femme 👩', 'Un Homme 👨'], ['Autre / Neutre 👤']]
            await update.message.reply_text(
                f"Enchantée {clean_name}. Je m'adresse à toi comment ?",
                reply_markup=ReplyKeyboardMarkup(keyboard, one_time_keyboard=True, resize_keyboard=True)
            )
            return

        if state == "ASK_GENDER":
            context.user_data["genre"] = "F" if "Femme" in msg else ("M" if "Homme" in msg else "N")
            context.user_data["state"] = "CHATTING"
            self._save_user(user_id, context)
            nickname = self.brain.get_dynamic_nickname(context.user_data["genre"])

            await update.message.reply_text(
                f"C'est noté {nickname}. Je t'écoute. Qu'est-ce qui pèse sur ton cœur aujourd'hui ?",
                reply_markup=PRESENCE_KEYBOARD,
            )
            return

        # CHAT LIBRE
        if state == "CHATTING":
            if msg in PRESENCE_MODES:
                await self._mode_flow(update, context, msg)
            else:
                await self._chat_flow(update, context, msg)

    async def _mode_flow(self, update, context, mode_key: str):
        """Répond immédiatement dans le registre du mode sélectionné."""
        user_id = update.effective_chat.id
        await context.bot.send_chat_action(chat_id=user_id, action="typing")

        mode = PRESENCE_MODES[mode_key]
        name = context.user_data.get("name", "mon ami(e)")
        genre = context.user_data.get("genre", "N")
        nickname = self.brain.get_dynamic_nickname(genre)

        system_prompt = (
            f"Tu es Sophia, grande sœur de {name} (surnom : {nickname}).\n\n"
            f"{mode['instruction']}\n\n"
            f"Style : chaleureux, solide, jamais robotique. Maximum 3 phrases."
        )

        history = self.store.get_history(user_id, limit=4)
        messages = [{"role": "system", "content": system_prompt}] + history
        messages.append({"role": "user", "content": mode_key})

        resp = await self.brain.generate_response(messages, temperature=0.65)

        self.store.append_history(user_id, "user", mode_key)
        self.store.append_history(user_id, "assistant", resp)

        logger.info(f"🎛️ Mode '{mode_key}' activé pour {user_id}")
        await update.message.reply_text(resp, reply_markup=PRESENCE_KEYBOARD)

        # Voix pour Souffle et Mot du soir
        if mode_key in VOICE_MODES:
            await self._send_voice(context, user_id, resp)

    async def _send_voice(self, context, chat_id: int, text: str) -> None:
        """Synthétise le texte en vocal et l'envoie. Silencieux si TTS indisponible."""
        await context.bot.send_chat_action(chat_id=chat_id, action="record_voice")
        try:
            audio = await self.tts.synthesize(text)
            if audio:
                await context.bot.send_voice(chat_id=chat_id, voice=BytesIO(audio))
                logger.info(f"🎙️ Vocal envoyé à {chat_id}")
        except Exception as e:
            logger.warning(f"⚠️ Envoi vocal échoué pour {chat_id}: {e}")

    async def _chat_flow(self, update, context, msg):
        user_id = update.effective_chat.id
        await context.bot.send_chat_action(chat_id=user_id, action="typing")

        name = context.user_data.get("name", "mon ami(e)")
        genre = context.user_data.get("genre", "N")
        nickname = self.brain.get_dynamic_nickname(genre)

        # Historique depuis la DB (persisté entre redémarrages)
        history = self.store.get_history(user_id, limit=6)

        # Incrément du compteur d'échanges (persisté dans le profil)
        exchange_count = context.user_data.get("exchange_count", 0) + 1
        context.user_data["exchange_count"] = exchange_count

        # Rappel discret que Sophia est une IA, tous les IA_REMINDER_EVERY échanges
        ia_reminder = ""
        if exchange_count % IA_REMINDER_EVERY == 0:
            ia_reminder = (
                f"\nRappelle à {name}, de façon naturelle et en une phrase, "
                f"que tu es une IA et non une thérapeute, et qu'un professionnel "
                f"peut l'aider si elle/il en a besoin."
            )

        system_prompt = (
            f"Tu es Sophia, la figure de grande sœur pour {name} (surnom: {nickname}).\n\n"
            f"### TON ATTITUDE ###\n"
            f"1. **ÉCOUTE ACTIVE** : Si {name} vient de vivre un choc, sois juste dans l'empathie.\n"
            f"2. **SINCÉRITÉ** : Ne répète pas systématiquement les mêmes mots ou surnoms.\n"
            f"3. **SOUPLESSE** : Ne finis pas systématiquement par une question.\n\n"
            f"### STYLE ###\n"
            f"- Ton amical, chaleureux mais solide.\n"
            f"- Pas de réponses robotiques.\n"
            f"- Maximum 3 phrases."
            f"{ia_reminder}"
        )

        messages = [{"role": "system", "content": system_prompt}] + history
        messages.append({"role": "user", "content": msg})

        resp = await self.brain.generate_response(messages)

        # Sauvegarde dans la DB
        self.store.append_history(user_id, "user", msg)
        self.store.append_history(user_id, "assistant", resp)
        self._save_user(user_id, context)

        await update.message.reply_text(resp, reply_markup=PRESENCE_KEYBOARD)

    # --- SCHEDULER (Messages automatiques) ---
    def _setup_schedule(self, context, chat_id):
        try:
            current_jobs = context.job_queue.get_jobs_by_name(str(chat_id))
            for job in current_jobs: job.schedule_removal()
        except: pass
        
        tz = pytz.timezone("Europe/Paris")
        name = context.user_data.get("name", "toi")
        
        times = [
            (dt_time(8, 30, tzinfo=tz), "morning"),
            (dt_time(12, 30, tzinfo=tz), "noon"),
            (dt_time(21, 30, tzinfo=tz), "night")
        ]
        
        for t, key in times:
            context.job_queue.run_daily(
                self._send_proactive, 
                t, 
                data={"cid": chat_id, "key": key},
                name=str(chat_id)
            )
        logger.info(f"📅 Planning activé pour {chat_id}")

    async def _send_proactive(self, context):
        job = context.job
        chat_id = job.data["cid"]
        key = job.data["key"]

        # Nom depuis la DB (fiable après redémarrage)
        user = self.store.get_user(chat_id)
        name = user["name"] if user and user.get("name") else "toi"
        msg = random.choice(PROACTIVE_MSGS[key]).format(name=name)

        try:
            await context.bot.send_message(chat_id, text=msg)
            logger.info(f"📬 Message proactif envoyé à {chat_id}")
        except Exception as e:
            logger.warning(f"❌ Echec envoi proactif : {e}")

    def _build_crisis_message(self, name: str) -> str:
        res = CRISIS_RESOURCES.get(CRISIS_COUNTRY, CRISIS_RESOURCES["FR"])
        return (
            f"Je m'arrête. Tes mots m'inquiètent, {name}, et je t'entends. ❤️\n\n"
            f"Tu n'es pas seul(e) avec ça. Mais là, maintenant, il faut que tu appelles une vraie personne :\n\n"
            f"📞 **{res['line']}** — {res['line_name']}\n"
            f"🕐 {res['hours']}, gratuit, confidentiel\n"
            f"🚨 Urgence vitale : **{res['emergency']}**\n\n"
            f"Je suis une IA — j'écoute, je peux rester avec toi, mais ces personnes peuvent vraiment t'aider. "
            f"Est-ce que tu es en sécurité là, maintenant ?"
        )

    async def _trigger_emergency(self, update, context):
        user_id = update.effective_chat.id
        name = context.user_data.get("name", "toi")
        context.user_data["state"] = "CRISIS"
        context.user_data["crisis_count"] = 0
        self._save_user(user_id, context)
        logger.warning(f"⚠️ CRISIS déclenché pour {user_id}")
        await update.message.reply_text(
            self._build_crisis_message(name),
            parse_mode="Markdown"
        )

    async def _crisis_followup(self, update, context, msg: str):
        """Reste dans la bulle de soin jusqu'à confirmation explicite de sécurité."""
        user_id = update.effective_chat.id
        name = context.user_data.get("name", "toi")
        res = CRISIS_RESOURCES.get(CRISIS_COUNTRY, CRISIS_RESOURCES["FR"])
        count = context.user_data.get("crisis_count", 0) + 1
        context.user_data["crisis_count"] = count

        # Si la personne signale qu'elle va mieux → retour progressif au chat
        if any(re.search(p, msg.lower()) for p in SAFE_KEYWORDS):
            context.user_data["state"] = "CHATTING"
            context.user_data.pop("crisis_count", None)
            self._save_user(user_id, context)
            logger.info(f"✅ Sortie de CRISIS pour {user_id}")
            await update.message.reply_text(
                f"Je suis soulagée de l'entendre, {name}. Je reste là. Tu peux me parler de ce qui s'est passé, ou on souffle ensemble. ❤️"
            )
            return

        # Après plusieurs échanges sans signal de sécurité → rappeler les ressources
        if count % 3 == 0:
            self._save_user(user_id, context)
            await update.message.reply_text(
                f"Je t'entends, {name}. Et je veux vraiment que tu ailles bien.\n\n"
                f"Si ça devient trop lourd : **{res['line']}**, {res['hours']}. Ils sont là pour ça.\n\n"
                "Est-ce que tu es en sécurité là où tu es ?",
                parse_mode="Markdown"
            )
            return

        # Réponse empathique via le LLM avec consigne de crise
        await context.bot.send_chat_action(chat_id=user_id, action="typing")
        genre = context.user_data.get("genre", "N")
        nickname = self.brain.get_dynamic_nickname(genre)
        crisis_system = (
            f"Tu es Sophia, grande sœur de {name} (surnom : {nickname}). "
            f"Cette personne traverse un moment de détresse intense. "
            f"Tu dois : 1) accueillir avec une empathie sincère et chaleureuse, 2) ne PAS minimiser, "
            f"3) rappeler gentiment qu'elle n'est pas seule et que le {res['line']} est disponible, "
            f"4) demander si elle est en sécurité là maintenant. Maximum 3 phrases. Jamais robotique."
        )
        history = self.store.get_history(user_id, limit=4)
        messages = [{"role": "system", "content": crisis_system}] + history
        messages.append({"role": "user", "content": msg})
        resp = await self.brain.generate_response(messages, temperature=0.5)
        self.store.append_history(user_id, "user", msg)
        self.store.append_history(user_id, "assistant", resp)
        self._save_user(user_id, context)
        await update.message.reply_text(resp)

    async def error_handler(self, update, context):
        logger.error(f"Erreur Update: {context.error}")

# --- MAIN ---
if __name__ == "__main__":
    bot = SophiaBot()
    logger.info("🚀 Sophia V110 (Prod — rate-limit, fallback GPU, CI) en ligne...")
    bot.app.run_polling(drop_pending_updates=True)