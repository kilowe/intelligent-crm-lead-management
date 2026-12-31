import json
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str
    operator_api_key: SecretStr

    crm_backend: Literal["mock", "hubspot"] = "mock"
    mock_fault_every: int = 0

    hubspot_token: SecretStr = SecretStr("")
    hubspot_portal_id: str = ""
    hubspot_pipeline_id: str = ""
    hubspot_stage_map: str = ""

    sync_max_attempts: int = 5
    sync_backoff_seconds: float = 2.0
    sync_backoff_max_seconds: float = 300.0
    # Longer than one job can take: at most ten calls with a ten-second timeout.
    sync_lease_seconds: int = 180

    @field_validator("hubspot_stage_map")
    @classmethod
    def stage_map_is_an_object(cls, value: str) -> str:
        if value:
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError("HUBSPOT_STAGE_MAP must be a JSON object") from exc
            if not isinstance(parsed, dict):
                raise ValueError("HUBSPOT_STAGE_MAP must be a JSON object")
        return value

    @property
    def stage_map(self) -> dict[str, str]:
        return {k: str(v) for k, v in json.loads(self.hubspot_stage_map or "{}").items()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
