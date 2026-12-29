"""Settings read from the environment (.env). Nothing secret is stored in code."""
import os
import re
import sys

from dotenv import load_dotenv

load_dotenv(interpolate=False)
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # project folder


def env_int(key, default):
    try:
        return int(os.getenv(key, default))
    except ValueError:
        return default


def clamp(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


CFG = dict(
    API_ID=env_int("API_ID", 0), API_HASH=os.getenv("API_HASH", ""),
    BOT_TOKEN=os.getenv("BOT_TOKEN", ""), ADMIN_IDS=os.getenv("ADMIN_IDS", ""),
    MIN_DELAY=env_int("MIN_DELAY", 8), MAX_DELAY=max(env_int("MAX_DELAY", 20), env_int("MIN_DELAY", 8)),
    MAX_PER_RUN=env_int("MAX_PER_RUN", 80), CONTACT_PHONE=os.getenv("CONTACT_PHONE") or "087500502",
    SESSION=os.path.join(os.path.abspath(os.getenv("DATA_DIR")) if os.getenv("DATA_DIR") else BASE, "sessions", "main"),
    SESSION_STRING=os.getenv("TELEGRAM_SESSION_STRING", "").strip(),  # alternative to the .session file (cloud hosting)
)
os.makedirs(os.path.dirname(CFG["SESSION"]), exist_ok=True)
if len(os.getenv("SECRET_KEY", "")) < 32 or len(set(os.getenv("SECRET_KEY", ""))) < 8:
    sys.exit("Set a random SECRET_KEY of 32+ characters in .env (see .env.example). Make one with: python -c \"import secrets;print(secrets.token_hex(32))\"")


# API for other websites (send Telegram messages). Keys are stored only as SHA-256 hashes:  API_KEYS=name:hash,name2:hash2
# Make one with:  python app.py apikey <name>
API_KEYS = {}
for _item in os.getenv("API_KEYS", "").split(","):
    _n, _, _h = _item.strip().partition(":")
    if re.fullmatch(r"[a-z0-9_-]{2,32}", _n) and re.fullmatch(r"[0-9a-f]{64}", _h.lower()):
        API_KEYS[_n] = _h.lower()
    elif _item.strip():
        print("API_KEYS: ignored an entry that is not name:sha256hash")
API_MAX_BATCH = clamp(os.getenv("API_MAX_BATCH", 20), 1, 100, 20)         # messages in one request
API_MAX_PER_DAY = clamp(os.getenv("API_MAX_PER_DAY", 300), 1, 5000, 300)  # messages per key per day (protects the Telegram account)
