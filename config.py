import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / '.env')


def normalize_database_url(raw_url: str | None) -> str:
    """Return a SQLAlchemy-compatible database URL with sqlite fallback."""
    url = (raw_url or '').strip()
    if not url:
        return f"sqlite:///{BASE_DIR / 'toko_warti_jaya.db'}"
    if url.startswith('postgres://'):
        return 'postgresql://' + url[len('postgres://'):]
    return url


def _parse_int_env(raw_value: str | None, default: int) -> int:
    try:
        parsed = int((raw_value or '').strip())
        return parsed if parsed > 0 else default
    except ValueError:
        return default


class Config:
    DEBUG = False
    TESTING = False
    # SQLite untuk penggunaan lokal; URI dapat diganti melalui environment.
    SQLALCHEMY_DATABASE_URI = normalize_database_url(os.environ.get('DATABASE_URL'))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        'pool_pre_ping': True,
        'pool_recycle': 300,
    }
    # Set a persistent secret in the environment for deployments.
    SECRET_KEY = os.environ.get('SECRET_KEY')
    API_TOKEN = os.environ.get('API_TOKEN')
    API_TOKENS = os.environ.get('API_TOKENS')
    API_RATE_LIMIT = _parse_int_env(os.environ.get('API_RATE_LIMIT'), default=300)
    AUTH_RATE_LIMIT = _parse_int_env(os.environ.get('AUTH_RATE_LIMIT'), default=20)
    RATE_LIMIT_WINDOW_SECONDS = _parse_int_env(os.environ.get('RATE_LIMIT_WINDOW_SECONDS'), default=60)
    BUSINESS_TIMEZONE = os.environ.get('BUSINESS_TIMEZONE', 'Asia/Jakarta')
    SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', 'false').lower() == 'true'
    BOOTSTRAP_ADMIN_USERNAME = os.environ.get('BOOTSTRAP_ADMIN_USERNAME')
    BOOTSTRAP_ADMIN_PASSWORD = os.environ.get('BOOTSTRAP_ADMIN_PASSWORD')

    # Konfigurasi AI opsional (tanpa secret default)
    AI_PROVIDER = (os.environ.get('AI_PROVIDER') or 'local').strip().lower()
    AI_MODEL = (os.environ.get('AI_MODEL') or '').strip()
    AI_API_KEY = (os.environ.get('AI_API_KEY') or '').strip()
    AI_TIMEOUT = _parse_int_env(os.environ.get('AI_TIMEOUT'), default=15)
    ALLOW_EXTERNAL_AI = os.environ.get('ALLOW_EXTERNAL_AI', 'false').strip().lower() == 'true'
