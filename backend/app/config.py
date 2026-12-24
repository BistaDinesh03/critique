import os
import secrets
import sys

from dotenv import load_dotenv

# Load environment variables from .env file if it exists
load_dotenv()


def _resolve_secret_key(app_env: str) -> str:
    """Return the session/OAuth signing key, never an empty one.

    An empty SECRET_KEY would let anyone forge session and OAuth-state
    tokens (itsdangerous happily signs with an empty HMAC key). In production
    we refuse to start rather than sign with a guessable key. Outside
    production we fall back to a random per-process key so local runs still
    work, with a warning that sessions will not survive a restart.
    """
    key = os.getenv("SECRET_KEY", "").strip()
    if key:
        return key
    if app_env.lower() == "production":
        raise RuntimeError(
            "SECRET_KEY is not set. Refusing to start with an empty signing key: "
            "set SECRET_KEY in the environment (see .env.example)."
        )
    print(
        "WARNING: SECRET_KEY is not set; using a random per-process signing key. "
        "Sessions and OAuth state will not survive a restart. Set SECRET_KEY in .env.",
        file=sys.stderr,
    )
    return secrets.token_urlsafe(32)

def _parse_owner_usernames(raw: str | None) -> set[str]:
    if raw is None:
        return {"BistaDinesh03"}

    usernames = (entry.strip() for entry in raw.split(","))
    return {username for username in usernames if username}

class Settings:
    """Application settings loaded from environment variables."""

    APP_NAME: str = "Critique"
    APP_ENV: str = os.getenv("APP_ENV", "development")
    APP_URL: str = os.getenv("APP_URL", "http://127.0.0.1:8000")
    SECRET_KEY: str = _resolve_secret_key(os.getenv("APP_ENV", "development"))
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./critique.db")

    # Database connection pool settings (for production / PostgreSQL)
    DB_POOL_SIZE: int = int(os.getenv("DB_POOL_SIZE", "5"))
    DB_MAX_OVERFLOW: int = int(os.getenv("DB_MAX_OVERFLOW", "10"))
    DB_POOL_TIMEOUT: int = int(os.getenv("DB_POOL_TIMEOUT", "30"))
    DB_POOL_RECYCLE: int = int(os.getenv("DB_POOL_RECYCLE", "1800"))
    DB_POOL_IDLE_TIMEOUT_SECONDS: int = int(
        os.getenv("DB_POOL_IDLE_TIMEOUT_SECONDS", "240")
    )

    # GitHub OAuth
    GITHUB_CLIENT_ID: str = os.getenv("GITHUB_CLIENT_ID", "")
    GITHUB_CLIENT_SECRET: str = os.getenv("GITHUB_CLIENT_SECRET", "")
    GITHUB_REDIRECT_URI: str = os.getenv("GITHUB_REDIRECT_URI", "http://127.0.0.1:8000/auth/callback")

    # Security
    SESSION_COOKIE_SECURE: bool = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"
    SESSION_COOKIE_MAX_AGE: int = int(os.getenv("SESSION_COOKIE_MAX_AGE", "604800"))  # 7 days
    IP_HASH_SALT: str = os.getenv("IP_HASH_SALT", "")
    HSTS_ENABLED: bool = os.getenv("HSTS_ENABLED", "true" if os.getenv("APP_ENV", "development").lower() == "production" else "false").lower() == "true"
    HSTS_MAX_AGE: int = int(os.getenv("HSTS_MAX_AGE", "31536000"))  # 1 year
    HSTS_INCLUDE_SUBDOMAINS: bool = os.getenv("HSTS_INCLUDE_SUBDOMAINS", "true").lower() == "true"
    HSTS_PRELOAD: bool = os.getenv("HSTS_PRELOAD", "false").lower() == "true"

    # Email (Resend) — passwordless magic link
    RESEND_API_KEY: str = os.getenv("RESEND_API_KEY", "")
    EMAIL_FROM: str = os.getenv("EMAIL_FROM", "")

    # Maker feedback notifications. NOTIFICATIONS_EMAIL_FROM is deliberately
    # separate from EMAIL_FROM so magic-link sign-in keeps its sender identity.
    NOTIFICATIONS_EMAIL_FROM: str = os.getenv("NOTIFICATIONS_EMAIL_FROM", "")
    FEEDBACK_NOTIFICATIONS_ENABLED: bool = os.getenv(
        "FEEDBACK_NOTIFICATIONS_ENABLED", "true"
    ).lower() == "true"
    NOTIFICATION_DISPATCH_INTERVAL_SECONDS: int = int(
        os.getenv("NOTIFICATION_DISPATCH_INTERVAL_SECONDS", "30")
    )
    NOTIFICATION_MAX_ATTEMPTS: int = int(os.getenv("NOTIFICATION_MAX_ATTEMPTS", "4"))
    NOTIFICATION_PREFERENCE_TOKEN_MAX_AGE_DAYS: int = int(
        os.getenv("NOTIFICATION_PREFERENCE_TOKEN_MAX_AGE_DAYS", "365")
    )
    DIGEST_RUN_SECRET: str = os.getenv("DIGEST_RUN_SECRET", "")

    def __init__(self):
        self.APP_ENV = os.getenv("APP_ENV", "development")
        self.APP_URL = os.getenv("APP_URL", "http://127.0.0.1:8000")
        self.DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./critique.db")
        self.DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "5"))
        self.DB_MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "10"))
        self.DB_POOL_TIMEOUT = int(os.getenv("DB_POOL_TIMEOUT", "30"))
        self.DB_POOL_RECYCLE = int(os.getenv("DB_POOL_RECYCLE", "1800"))
        self.DB_POOL_IDLE_TIMEOUT_SECONDS = int(
            os.getenv("DB_POOL_IDLE_TIMEOUT_SECONDS", "240")
        )
        self.GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID", "")
        self.GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET", "")
        self.GITHUB_REDIRECT_URI = os.getenv("GITHUB_REDIRECT_URI", "http://127.0.0.1:8000/auth/callback")
        self.ANALYTICS_OWNER_USERNAMES: set[str] = _parse_owner_usernames(os.environ.get("ANALYTICS_OWNER_USERNAMES"))
        self.SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"
        self.SESSION_COOKIE_MAX_AGE = int(os.getenv("SESSION_COOKIE_MAX_AGE", "604800"))
        self.RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
        self.EMAIL_FROM = os.getenv("EMAIL_FROM", "")
        self.NOTIFICATIONS_EMAIL_FROM = os.getenv("NOTIFICATIONS_EMAIL_FROM", "")
        self.FEEDBACK_NOTIFICATIONS_ENABLED = os.getenv(
            "FEEDBACK_NOTIFICATIONS_ENABLED", "true"
        ).lower() == "true"
        self.NOTIFICATION_DISPATCH_INTERVAL_SECONDS = int(
            os.getenv("NOTIFICATION_DISPATCH_INTERVAL_SECONDS", "30")
        )
        self.NOTIFICATION_MAX_ATTEMPTS = int(os.getenv("NOTIFICATION_MAX_ATTEMPTS", "4"))
        self.NOTIFICATION_PREFERENCE_TOKEN_MAX_AGE_DAYS = int(
            os.getenv("NOTIFICATION_PREFERENCE_TOKEN_MAX_AGE_DAYS", "365")
        )
        self.DIGEST_RUN_SECRET = os.getenv("DIGEST_RUN_SECRET", "")
        self.SECRET_KEY = os.getenv("SECRET_KEY") or getattr(self.__class__, "SECRET_KEY", None) or _resolve_secret_key(self.APP_ENV)

    @property
    def is_production(self) -> bool:
        """Whether the app is running in production mode."""
        return self.APP_ENV.lower() == "production"


settings = Settings()
