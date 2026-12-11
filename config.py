from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent


def _parse_int_list(value: object) -> object:
    if isinstance(value, str):
        return [int(part.strip()) for part in value.split(",") if part.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    bot_token: str = Field(default="")
    # Только для разового первичного переноса в таблицу admins (Шаг 3.1).
    admin_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    owner_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    catalog_sheet_url: str = ""
    sheet_gid_sticks: str = ""
    sheet_gid_gear: str = ""
    sheet_gid_accessories: str = ""
    admin_chat: str = ""
    seller_chat: str = ""
    shop_tz: str = "Europe/Moscow"

    @field_validator("admin_ids", "owner_ids", mode="before")
    @classmethod
    def split_id_list(cls, value: object) -> object:
        return _parse_int_list(value)

    @field_validator("bot_token")
    @classmethod
    def require_bot_token(cls, value: str) -> str:
        token = value.strip()
        if not token:
            raise ValueError("BOT_TOKEN пустой. Заполни его в файле .env")
        return token

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.shop_tz)

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admin_ids

    def is_owner(self, user_id: int) -> bool:
        return user_id in self.owner_ids


settings = Settings()
