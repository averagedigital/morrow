import re
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", env_ignore_empty=True)
    telegram_owner_id: int = Field(gt=0)
    telegram_second_owner_id: int | None = Field(None, gt=0)
    address_by_chat: dict[int, Annotated[str, Field(min_length=1, max_length=80)]] = Field(
        default_factory=dict
    )
    telegram_bot_token: SecretStr
    telegram_transport: Literal["polling", "webhook"] = "polling"
    telegram_webhook_secret: SecretStr | None = None
    self_edit: bool = False
    status_custom_emoji_id: str | None = Field(None, pattern=r"^\d+$")
    celebration_effect_id: str | None = Field(None, pattern=r"^\d+$")
    stickers: dict[
        Annotated[str, Field(min_length=1, max_length=80)],
        Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]+$")],
    ] = Field(default_factory=dict)
    data_dir: Path = Path("/data")
    timezone: str = "UTC"
    quiet_start: int = Field(22, ge=0, le=23)
    quiet_end: int = Field(9, ge=0, le=23)
    daily_limit: int = Field(5, ge=1)
    cooldown_seconds: int = Field(10800, ge=0)
    active_seconds: int = Field(1800, ge=0)
    group_seconds: float = Field(2, ge=0, le=30)
    max_bytes: int = Field(12_000_000, ge=1, le=20_000_000)
    max_audio_seconds: int = Field(600, ge=1)
    max_chars: int = Field(48000, ge=1024, le=120000)
    run_seconds: int = Field(120, ge=5)
    model_steps: int = Field(24, ge=4, le=80)

    @property
    def owners(self):
        return {i for i in (self.telegram_owner_id, self.telegram_second_owner_id) if i is not None}

    @model_validator(mode="after")
    def validate_config(self):
        if self.telegram_transport == "webhook" and (
            not self.telegram_webhook_secret
            or not re.fullmatch(
                r"[A-Za-z0-9_-]{32,256}", self.telegram_webhook_secret.get_secret_value()
            )
        ):
            raise ValueError("webhook transport requires a strong Telegram webhook secret")
        ZoneInfo(self.timezone)
        if self.quiet_start == self.quiet_end:
            raise ValueError("quiet hours need distinct boundaries")
        return self
