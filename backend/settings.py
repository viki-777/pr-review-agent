"""Validated configuration. Secrets are excluded from repr and diagnostics."""
import os
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field, SecretStr, model_validator, ConfigDict

class Settings(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    llm_provider: Literal["groq", "fake"] = "groq"
    enable_real_llm: bool = False
    groq_api_key: SecretStr = SecretStr("")
    groq_model: str = "llama-3.3-70b-versatile"
    groq_fallback_model: str = "llama-3.1-8b-instant"
    embedding_provider: Literal["local", "fake"] = "local"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_revision: str = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
    embedding_dimensions: int = Field(default=384, gt=0)
    model_cache: str = str(Path(__file__).resolve().parents[1] / ".cache" / "models")
    local_files_only: bool = True
    confidence_threshold: float = Field(default=.95, ge=0, le=1)
    daily_budget: float = Field(default=1, ge=0)
    input_price: float = Field(default=0, ge=0)
    output_price: float = Field(default=0, ge=0)
    llm_timeout: float = Field(default=45, gt=0, le=180)
    max_input_chars: int = Field(default=24000, gt=100)
    max_output_tokens: int = Field(default=2048, gt=0)
    allowed_repos: list[str] = Field(default_factory=list)
    auto_post: bool = False
    calibration_file: str | None = None

    @model_validator(mode="after")
    def validate_real_provider(self):
        if self.enable_real_llm and self.llm_provider == "groq":
            key = self.groq_api_key.get_secret_value()
            if not key or "replace" in key.lower():
                raise ValueError("A valid GROQ_API_KEY is required when ENABLE_REAL_LLM=true")
        return self

def get_settings() -> Settings:
    mapping = {
        "llm_provider": "LLM_PROVIDER", "enable_real_llm": "ENABLE_REAL_LLM",
        "groq_api_key": "GROQ_API_KEY", "groq_model": "GROQ_MODEL",
        "groq_fallback_model": "GROQ_FALLBACK_MODEL", "embedding_provider": "EMBEDDING_PROVIDER",
        "embedding_model": "EMBEDDING_MODEL", "embedding_revision": "EMBEDDING_REVISION",
        "embedding_dimensions": "EMBEDDING_DIMENSIONS", "model_cache": "MODEL_CACHE",
        "local_files_only": "EMBEDDING_LOCAL_FILES_ONLY", "confidence_threshold": "HITL_CONFIDENCE_THRESHOLD",
        "daily_budget": "DAILY_BUDGET_USD", "input_price": "COST_PER_1M_INPUT_USD",
        "output_price": "COST_PER_1M_OUTPUT_USD", "llm_timeout": "LLM_TIMEOUT_SECONDS",
        "max_input_chars": "MAX_INPUT_CHARS", "max_output_tokens": "MAX_OUTPUT_TOKENS",
        "auto_post": "AUTO_POST_ENABLED",
        "calibration_file": "CALIBRATION_FILE",
    }
    values = {key: os.environ[env] for key, env in mapping.items() if env in os.environ}
    values["allowed_repos"] = [r.strip() for r in os.getenv("ALLOWED_REPOS", "").split(",") if r.strip()]
    return Settings(**values)
