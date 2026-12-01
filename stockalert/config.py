"""Settings loaded from .env (optional) and environment variables."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "stocks.db"
RULES_PATH = ROOT / "config" / "alert_rules.json"


def _load_env():
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


_load_env()


def get(key, default=""):
    return os.environ.get(key, default)


if get("DB_PATH"):
    DB_PATH = Path(get("DB_PATH"))

UNIVERSE = get("UNIVERSE", "nifty500").lower()
INSTANT_PRIORITY = get("INSTANT_PRIORITY", "P1").upper()


def load_rules():
    """Alert thresholds (user-editable JSON)."""
    with open(RULES_PATH, encoding="utf-8") as f:
        return json.load(f)
