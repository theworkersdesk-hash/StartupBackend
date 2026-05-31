from __future__ import annotations

import os
from dataclasses import dataclass, field

# Insecure development-only defaults. If any of these reach a production boot
# they let an attacker forge JWTs, recompute identity/email hashes, or decrypt
# PII — so production refuses to start while they are in place (see
# Settings.__post_init__).
_INSECURE_DEFAULTS = {
    "JWT_SECRET": "09d25e094faa6ca2556c818166b7a9563b93f7099f6f0f4caa6cf63b88e8d3e7",
    "HASH_PEPPER": "dev-pepper-change-in-prod",
    "PII_ENCRYPTION_KEY": "dev-pii-key-change-in-prod",
}


@dataclass(frozen=True)
class Settings:
    app_env: str = field(default_factory=lambda: os.getenv("APP_ENV", "development"))
    api_host: str = field(default_factory=lambda: os.getenv("API_HOST", "0.0.0.0"))
    api_port: int = field(default_factory=lambda: int(os.getenv("API_PORT", "8000")))
    bootstrap_demo_data: bool = field(
        default_factory=lambda: os.getenv("APP_BOOTSTRAP_DEMO_DATA", "false").lower() in {"1", "true", "yes"}
    )

    # Database
    DATABASE_URL: str = field(
        default_factory=lambda: os.getenv(
            "DATABASE_URL",
            os.getenv("POSTGRES_URL", "postgresql+asyncpg://undiscovered:undiscovered@localhost:5432/undiscovered"),
        )
    )
    mongo_url: str = field(
        default_factory=lambda: os.getenv("MONGO_URL", "mongodb://localhost:27017/undiscovered")
    )
    redis_url: str = field(
        default_factory=lambda: os.getenv("REDIS_URL", "redis://localhost:6379/0")
    )

    # Crypto / PII
    HASH_PEPPER: str = field(
        default_factory=lambda: os.getenv("HASH_PEPPER", "dev-pepper-change-in-prod")
    )
    PII_ENCRYPTION_KEY: str = field(
        default_factory=lambda: os.getenv("PII_ENCRYPTION_KEY", "dev-pii-key-change-in-prod")
    )

    # JWT
    JWT_SECRET: str = field(
        default_factory=lambda: os.getenv(
            "JWT_SECRET",
            "09d25e094faa6ca2556c818166b7a9563b93f7099f6f0f4caa6cf63b88e8d3e7",
        )
    )
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = field(default_factory=lambda: int(os.getenv("JWT_EXPIRE_MINUTES", str(60 * 24 * 7))))

    # CORS — comma-separated allow-list. Defaults to the local dev web origins.
    # NEVER use "*" with credentials; the production guard below enforces this.
    CORS_ALLOW_ORIGINS: str = field(
        default_factory=lambda: os.getenv(
            "CORS_ALLOW_ORIGINS",
            "http://localhost:3000,http://localhost:3001,http://localhost:3002",
        )
    )

    # Auth cookie. The token is also issued as an http-only cookie so the SPA
    # can move off localStorage (XSS-readable). Secure is forced on in prod.
    AUTH_COOKIE_NAME: str = field(default_factory=lambda: os.getenv("AUTH_COOKIE_NAME", "access_token"))
    AUTH_COOKIE_SAMESITE: str = field(default_factory=lambda: os.getenv("AUTH_COOKIE_SAMESITE", "lax"))

    # Trusted reverse-proxy CIDRs. X-Forwarded-For is honoured ONLY when the
    # socket peer is inside this set; otherwise the header is ignored (it is
    # attacker-controlled) and the socket peer IP is used for rate limiting.
    # Empty (default) = trust nothing, which is the safe default. In production
    # behind Cloudflare/nginx, set this to the proxy's egress range(s).
    TRUSTED_PROXY_CIDRS: str = field(
        default_factory=lambda: os.getenv("TRUSTED_PROXY_CIDRS", "")
    )

    # Email relay (SMTP). When SMTP_ENABLED=true, mails are sent via aiosmtplib;
    # otherwise they are mirrored to /tmp/undiscovered-outbox/ (dev stub).
    SMTP_ENABLED: bool = field(
        default_factory=lambda: os.getenv("SMTP_ENABLED", "false").lower() in {"1", "true", "yes"}
    )
    SMTP_HOST: str = field(default_factory=lambda: os.getenv("SMTP_HOST", "localhost"))
    SMTP_PORT: int = field(default_factory=lambda: int(os.getenv("SMTP_PORT", "1025")))
    SMTP_USERNAME: str = field(default_factory=lambda: os.getenv("SMTP_USERNAME", ""))
    SMTP_PASSWORD: str = field(default_factory=lambda: os.getenv("SMTP_PASSWORD", ""))
    SMTP_STARTTLS: bool = field(
        default_factory=lambda: os.getenv("SMTP_STARTTLS", "true").lower() in {"1", "true", "yes"}
    )
    SMTP_USE_TLS: bool = field(
        default_factory=lambda: os.getenv("SMTP_USE_TLS", "false").lower() in {"1", "true", "yes"}
    )
    SMTP_FROM: str = field(
        default_factory=lambda: os.getenv("SMTP_FROM", "notifications@undiscovered.in")
    )
    SMTP_FROM_NAME: str = field(
        default_factory=lambda: os.getenv("SMTP_FROM_NAME", "Undiscovered")
    )
    EMAIL_RELAY_DOMAIN: str = field(
        default_factory=lambda: os.getenv("EMAIL_RELAY_DOMAIN", "relay.undiscovered.example")
    )
    WEB_BASE_URL: str = field(
        default_factory=lambda: os.getenv("WEB_BASE_URL", "http://localhost:3000")
    )

    # Request/response audit log (MongoDB `request_logs`). Captures every API
    # request + response with credentials/PII redacted. TTL bounds growth;
    # set REQUEST_LOG_TTL_DAYS=0 to keep forever.
    REQUEST_LOG_ENABLED: bool = field(
        default_factory=lambda: os.getenv("REQUEST_LOG_ENABLED", "true").lower() in {"1", "true", "yes"}
    )
    REQUEST_LOG_TTL_DAYS: int = field(
        default_factory=lambda: int(os.getenv("REQUEST_LOG_TTL_DAYS", "90"))
    )
    REQUEST_LOG_MAX_BODY_BYTES: int = field(
        default_factory=lambda: int(os.getenv("REQUEST_LOG_MAX_BODY_BYTES", "65536"))
    )

    # Scheduler
    SCHEDULER_ENABLED: bool = field(
        default_factory=lambda: os.getenv("SCHEDULER_ENABLED", "true").lower() in {"1", "true", "yes"}
    )

    # Aliases for backward compatibility
    @property
    def postgres_url(self) -> str:
        return self.DATABASE_URL

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"production", "prod"}

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.CORS_ALLOW_ORIGINS.split(",") if o.strip()]

    @property
    def cookie_secure(self) -> bool:
        # Secure cookies are mandatory in production; in dev (http://localhost)
        # they must be off or the browser drops them.
        return self.is_production

    @property
    def trusted_proxy_cidrs(self) -> list[str]:
        return [c.strip() for c in self.TRUSTED_PROXY_CIDRS.split(",") if c.strip()]

    def __post_init__(self) -> None:
        # Fail-fast: a production boot must never run on the shipped insecure
        # defaults, and must never expose a credentialed wildcard CORS policy.
        if not self.is_production:
            return
        offenders = [
            name
            for name, insecure in _INSECURE_DEFAULTS.items()
            if getattr(self, name) == insecure
        ]
        if offenders:
            raise RuntimeError(
                "Refusing to start in production with insecure default secrets: "
                + ", ".join(sorted(offenders))
                + ". Set them via environment variables / Doppler."
            )
        if "*" in self.cors_origins:
            raise RuntimeError(
                "Refusing to start in production with CORS_ALLOW_ORIGINS='*'. "
                "List explicit web origins."
            )


settings = Settings()
