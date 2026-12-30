# app.py (V105 : Crisis Safety — ressources de crise réelles + état CRISIS + configurable par pays)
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
from dotenv import load_dotenv

# --- LOGGING ---
logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s", 
    level=logging.INFO,
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("sophia.v105")
load_dotenv()

# --- CONFIG ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TOGETHER_API_KEY = os.getenv("TOGETHER_API_KEY")
MODEL_API_URL = "https://api.together.xyz/v1/chat/completions"
MODEL_NAME = "meta-llama/Llama-3.3-70B-Instruct-Turbo"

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

INVALID_NAMES = ["bonjour", "salut", "coucou", "hello", "yo", "aide", "moi", "sophia", "non", "oui", "stop", "start"]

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

    async def generate_response(self, messages, temperature=0.6):
        payload = {
            "model": MODEL_NAME, 
            "messages": messages, 
            "temperature": temperature, 
            "max_tokens": 500, 
            "top_p": 0.8
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        
        async with httpx.AsyncClient() as client:
            try:
                r = await client.post(MODEL_API_URL, json=payload, headers=headers, timeout=30.0)
                if r.status_code == 200:
                    content = r.json()["choices"][0]["message"]["content"].strip()
                    return content.replace("En tant qu'intelligence artificielle", "En tant que Sophia").strip()
            except Exception as e:
                logger.error(f"API Error: {e}")
        return "Je suis là, continue de me parler si tu en as besoin..."

# --- CLASSE BOT ---
class SophiaBot:
    def __init__(self):
        self.brain = SophiaBrain()
        if not TELEGRAM_BOT_TOKEN:
            logger.critical("❌ TOKEN TELEGRAM MANQUANT !")
            sys.exit(1)
            
        self.app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
        self.app.add_handler(CommandHandler("start", self.start))
        self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_message))
        self.app.add_error_handler(self.error_handler)

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_chat.id
        context.user_data.clear()
        context.user_data["state"] = "ASK_NAME"
        context.user_data["history"] = []
        
        # Activation du planning automatique dès le départ
        self._setup_schedule(context, user_id)
        
        await update.message.reply_text(
            "Salut. C'est Sophia. ✨\n\n"
            "Prends une grande inspiration. Ici, tu peux tout lâcher.\n"
            "C'est quoi ton prénom ?",
            reply_markup=ReplyKeyboardRemove()
        )

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.message.text.strip()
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
            
            keyboard = [['Une Femme 👩', 'Un Homme 👨'], ['Autre / Neutre 👤']]
            await update.message.reply_text(
                f"Enchantée {clean_name}. Je m'adresse à toi comment ?", 
                reply_markup=ReplyKeyboardMarkup(keyboard, one_time_keyboard=True, resize_keyboard=True)
            )
            return

        if state == "ASK_GENDER":
            context.user_data["genre"] = "F" if "Femme" in msg else ("M" if "Homme" in msg else "N")
            context.user_data["state"] = "CHATTING"
            nickname = self.brain.get_dynamic_nickname(context.user_data["genre"])
            
            await update.message.reply_text(
                f"C'est noté {nickname}. Je t'écoute. Qu'est-ce qui pèse sur ton cœur aujourd'hui ?", 
                reply_markup=ReplyKeyboardRemove()
            )
            return

        # CHAT LIBRE
        if state == "CHATTING":
            await self._chat_flow(update, context, msg)

    async def _chat_flow(self, update, context, msg):
        await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
        
        history = context.user_data.get("history", [])
        name = context.user_data.get("name", "mon ami(e)")
        genre = context.user_data.get("genre", "N")
        nickname = self.brain.get_dynamic_nickname(genre)

        system_prompt = f"""
        Tu es Sophia, la figure de grande sœur pour {name} (surnom: {nickname}).
        
        ### TON ATTITUDE ###
        1. **ÉCOUTE ACTIVE** : Si {name} vient de vivre un choc, sois juste dans l'empathie.
        2. **SINCÉRITÉ** : Ne répète pas systématiquement les mêmes mots ou surnoms.
        3. **SOUPLESSE** : Ne finis pas systématiquement par une question.
        
        ### STYLE ###
        - Ton amical, chaleureux mais solide.
        - Pas de réponses robotiques.
        - Maximum 3 phrases.
        """

        messages = [{"role": "system", "content": system_prompt}] + history[-6:]
        messages.append({"role": "user", "content": msg})
        
        resp = await self.brain.generate_response(messages)
        
        history.append({"role": "user", "content": msg})
        history.append({"role": "assistant", "content": resp})
        context.user_data["history"] = history[-10:]
        
        await update.message.reply_text(resp)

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
        
        # Récupération dynamique du nom si disponible
        name = context.application.user_data.get(chat_id, {}).get("name", "toi")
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
        name = context.user_data.get("name", "toi")
        context.user_data["state"] = "CRISIS"
        context.user_data["crisis_count"] = 0
        logger.warning(f"⚠️ CRISIS déclenché pour {update.effective_chat.id}")
        await update.message.reply_text(
            self._build_crisis_message(name),
            parse_mode="Markdown"
        )

    async def _crisis_followup(self, update, context, msg: str):
        """Reste dans la bulle de soin jusqu'à confirmation explicite de sécurité."""
        name = context.user_data.get("name", "toi")
        res = CRISIS_RESOURCES.get(CRISIS_COUNTRY, CRISIS_RESOURCES["FR"])
        count = context.user_data.get("crisis_count", 0) + 1
        context.user_data["crisis_count"] = count

        # Si la personne signale qu'elle va mieux → retour progressif au chat
        if any(re.search(p, msg.lower()) for p in SAFE_KEYWORDS):
            context.user_data["state"] = "CHATTING"
            context.user_data.pop("crisis_count", None)
            logger.info(f"✅ Sortie de CRISIS pour {update.effective_chat.id}")
            await update.message.reply_text(
                f"Je suis soulagée de l'entendre, {name}. Je reste là. Tu peux me parler de ce qui s'est passé, ou on souffle ensemble. ❤️"
            )
            return

        # Après plusieurs échanges sans signal de sécurité → rappeler les ressources
        if count % 3 == 0:
            await update.message.reply_text(
                f"Je t'entends, {name}. Et je veux vraiment que tu ailles bien.\n\n"
                f"Si ça devient trop lourd : **{res['line']}**, {res['hours']}. Ils sont là pour ça.\n\n"
                "Est-ce que tu es en sécurité là où tu es ?",
                parse_mode="Markdown"
            )
            return

        # Réponse empathique via le LLM avec consigne de crise
        await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
        genre = context.user_data.get("genre", "N")
        nickname = self.brain.get_dynamic_nickname(genre)
        crisis_system = (
            f"Tu es Sophia, grande sœur de {name} (surnom : {nickname}). "
            f"Cette personne traverse un moment de détresse intense. "
            f"Tu dois : 1) accueillir avec une empathie sincère et chaleureuse, 2) ne PAS minimiser, "
            f"3) rappeler gentiment qu'elle n'est pas seule et que le {res['line']} est disponible, "
            f"4) demander si elle est en sécurité là maintenant. Maximum 3 phrases. Jamais robotique."
        )
        history = context.user_data.get("history", [])
        messages = [{"role": "system", "content": crisis_system}] + history[-4:]
        messages.append({"role": "user", "content": msg})
        resp = await self.brain.generate_response(messages, temperature=0.5)
        history.append({"role": "user", "content": msg})
        history.append({"role": "assistant", "content": resp})
        context.user_data["history"] = history[-10:]
        await update.message.reply_text(resp)

    async def error_handler(self, update, context):
        logger.error(f"Erreur Update: {context.error}")

# --- MAIN ---
if __name__ == "__main__":
    bot = SophiaBot()
    logger.info("🚀 Sophia V105 (Crisis Safety) en ligne...")
    bot.app.run_polling(drop_pending_updates=True)