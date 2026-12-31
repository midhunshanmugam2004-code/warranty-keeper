from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    secret_key: str = "dev-insecure-change-me"
    app_base_url: str = "http://localhost:8000"
    cookie_secure: bool = False
    session_max_age_seconds: int = 43200  # 12 hours (when "Keep me signed in" is unchecked)
    keep_signed_in_max_age_seconds: int = 2592000  # 30 days (when "Keep me signed in" is checked)

    mongo_uri: str = "mongodb://mongodb:27017/warranty_keeper"
    mongo_db_name: str = "warranty_keeper"

    upload_dir: str = "/data/uploads"
    keyring_dir: str = "/data/keyring"
    max_upload_mb: int = 5

    otp_expire_minutes: int = 10
    otp_max_attempts: int = 5
    otp_resend_cooldown_seconds: int = 60

    login_max_attempts: int = 10
    login_lockout_minutes: int = 15
    rate_limit_max_requests: int = 30
    rate_limit_window_seconds: int = 900

    reminder_days_before: int = 7
    reminder_days_list: str = "30,7"
    reminder_run_hour: int = 9
    reminder_run_minute: int = 0
    reminder_poll_seconds: int = 900  # 15 minutes (retries offline emails & fires desktop alerts)
    tz: str = "Asia/Kolkata"

    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_app_password: str = ""
    smtp_from_name: str = "Warranty Keeper"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def smtp_configured(self) -> bool:
        return bool(
            self.smtp_user
            and self.smtp_app_password
            and "replace-with" not in self.smtp_app_password
            and "your-address@gmail.com" not in self.smtp_user
        )

    @property
    def parsed_reminder_days(self) -> list[int]:
        return parse_reminder_days(self.reminder_days_list, fallback=self.reminder_days_before)

    def validate_runtime_security(self) -> None:
        if self.app_env.lower() == "production":
            insecure = (
                not self.secret_key
                or len(self.secret_key) < 32
                or "dev-insecure" in self.secret_key
                or "replace-with" in self.secret_key
            )
            if insecure:
                raise RuntimeError(
                    "Refusing to start in production with a missing, short (<32 chars), or default SECRET_KEY."
                )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


def parse_reminder_days(raw: str | list[int] | None, fallback: int = 7) -> list[int]:
    """Parse reminder lead days into a sorted unique list of positive ints (ascending)."""
    values: set[int] = set()
    if isinstance(raw, list):
        for item in raw:
            try:
                num = int(item)
                if 1 <= num <= 365:
                    values.add(num)
            except (TypeError, ValueError):
                continue
    elif isinstance(raw, str):
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                num = int(part)
                if 1 <= num <= 365:
                    values.add(num)
            except ValueError:
                continue
    if not values:
        return [max(1, min(365, int(fallback)))]
    return sorted(values)


@lru_cache
def get_settings() -> Settings:
    return Settings()
