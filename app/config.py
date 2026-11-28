"""All settings, read from the environment (populated from .env)."""
import os
from pathlib import Path


def _str(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def _int(name: str, default: int) -> int:
    return int(_str(name, str(default)))


ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SECRET_KEY = _str("SECRET_KEY")
SESSION_HOURS = _int("SESSION_HOURS", 12)
COOKIE_SECURE = _str("COOKIE_SECURE", "false").lower() in ("1", "true", "yes")
PUBLIC_BASE_URL = _str("PUBLIC_BASE_URL").rstrip("/")

HOST = _str("HOST", "127.0.0.1")
PORT = _int("PORT", 8000)
ROOT = Path(__file__).resolve().parent.parent


def _path(name: str, default: str) -> Path:
    """Relative paths are relative to the project folder, not to wherever the app was started."""
    return (ROOT / Path(_str(name, default)).expanduser()).resolve()


DATA_DIR = _path("DATA_DIR", "data")
MAX_UPLOAD = _int("MAX_UPLOAD_MB", 500) * 1024 * 1024
MAX_IMAGE = _int("MAX_IMAGE_MB", 20) * 1024 * 1024
# one upload request may carry several files
MAX_REQUEST = _int("MAX_REQUEST_MB", max(1000, MAX_UPLOAD // 1024 // 1024)) * 1024 * 1024
# reverse proxies whose X-Forwarded-For is trusted (comma separated)
FORWARDED_ALLOW_IPS = _str("FORWARDED_ALLOW_IPS", "127.0.0.1")

OLLAMA_URL = _str("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = _str("OLLAMA_MODEL", "gemma4:e4b")
OCR_LANGS = [l.strip() for l in _str("OCR_LANGS", "en,bn").split(",") if l.strip()]
FONT_PATH = _str("FONT_PATH")
GLOSSARY_FILE = _path("GLOSSARY_FILE", "app/glossary.txt")
DEFAULT_LANG = _str("DEFAULT_LANG", "bn")


def require_password() -> None:
    if not ADMIN_PASSWORD:
        raise SystemExit("ADMIN_PASSWORD is not set. Copy .env_example to .env and set it.")
