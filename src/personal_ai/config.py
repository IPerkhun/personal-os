import os
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_owner_id: int | None = None
    timezone: str = "Europe/Moscow"
    telegram_ui_mode: Literal["image", "native", "text"] = "image"
    database_path: Path = Path("data/personal-ai.sqlite3")
    chat_mode: str = "local"
    chat_base_url: str = "http://127.0.0.1:1234/v1"
    chat_model: str = ""
    chat_api_key: SecretStr = SecretStr("")
    chat_timeout: float = Field(default=90, gt=0)
    chat_max_tokens: int | None = Field(default=1200, gt=0)
    chat_context_tokens: int = Field(default=8192, ge=4096)
    agent_deadline: float = Field(default=80, ge=10, le=180)
    chat_reasoning_effort: str | None = None
    proactive_review_enabled: bool = False
    web_search_enabled: bool = True
    web_search_timeout: int = Field(default=8, ge=1, le=30)
    embedding_backend: str = "local"
    embedding_model: str = "Qwen/Qwen3-Embedding-0.6B"
    embedding_base_url: str = "http://127.0.0.1:1234/v1"
    embedding_api_key: SecretStr = SecretStr("")
    embedding_revision: str = ""
    embedding_device: str = "auto"
    embedding_timeout: float = Field(default=45, gt=0)
    embedding_query_instruction: str = (
        "Given a web search query, retrieve relevant passages that answer the query"
    )

    @field_validator("chat_mode")
    @classmethod
    def chat_mode_valid(cls, value):
        if value not in {"local", "cloud"}:
            raise ValueError("CHAT_MODE: local или cloud")
        return value

    @field_validator("embedding_backend")
    @classmethod
    def backend_valid(cls, value):
        if value not in {"local", "openai_compatible"}:
            raise ValueError("EMBEDDING_BACKEND: local или openai_compatible")
        return value

    @field_validator("timezone")
    @classmethod
    def zone_valid(cls, value):
        ZoneInfo(value)
        return value

    @classmethod
    def load(cls, path: str | Path = ".env"):
        load_dotenv(path, override=False)
        values = {}
        for key in cls.model_fields:
            value = os.getenv(key.upper())
            if value is not None:
                if key in {"telegram_owner_id", "chat_max_tokens"} and not value.strip():
                    value = None
                values[key] = value
        return cls(**values)
