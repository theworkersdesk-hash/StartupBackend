from __future__ import annotations

import os
from dataclasses import dataclass, field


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

    # Email relay (SMTP)
    SMTP_HOST: str = field(default_factory=lambda: os.getenv("SMTP_HOST", "localhost"))
    SMTP_PORT: int = field(default_factory=lambda: int(os.getenv("SMTP_PORT", "1025")))
    EMAIL_RELAY_DOMAIN: str = field(
        default_factory=lambda: os.getenv("EMAIL_RELAY_DOMAIN", "relay.undiscovered.example")
    )
    WEB_BASE_URL: str = field(
        default_factory=lambda: os.getenv("WEB_BASE_URL", "http://localhost:3000")
    )

    # Scheduler
    SCHEDULER_ENABLED: bool = field(
        default_factory=lambda: os.getenv("SCHEDULER_ENABLED", "true").lower() in {"1", "true", "yes"}
    )

    # Aliases for backward compatibility
    @property
    def postgres_url(self) -> str:
        return self.DATABASE_URL


settings = Settings()
