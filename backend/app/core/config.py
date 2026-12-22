from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Reading the repository root .env works when running Python from backend/.
# Docker Compose also injects variables through env_file: .env.
REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    database_url: str = "sqlite+pysqlite:///./local.db"
    cors_origins: str = "http://localhost:5173"
    # Optional admin area; disabled by default and protected by a shared token.
    admin_enabled: bool = False
    admin_token: SecretStr = SecretStr("")
    git_sha: str = "unknown"
    upload_dir: Path = Path("./uploads")
    max_upload_mb: int = 20

    # Local operation journal; full document/prompt bodies require explicit opt-in.
    expertise_log_dir: Path | None = None
    expertise_log_capture_payloads: bool = False

    ocr_backend: Literal["tesseract", "paddleocr"] = "tesseract"
    ocr_dpi: int = Field(default=200, ge=72, le=400)
    ocr_timeout_seconds: float = Field(default=60.0, gt=0)
    max_pdf_pages: int = Field(default=500, ge=1)
    paddle_detection_model_dir: str | None = None
    paddle_recognition_model_dir: str | None = None

    # SecretStr redacts the key in Settings repr and error messages.
    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"
    deepseek_thinking: Literal["enabled", "disabled"] = "disabled"
    deepseek_timeout_seconds: float = Field(default=60.0, gt=0)
    deepseek_connect_attempts: int = Field(default=3, ge=1, le=3)
    deepseek_max_tokens: int = Field(default=6000, ge=1)
    requirements_expert_max_tokens: int = Field(default=48000, ge=1, le=128000)
    requirements_expert_timeout_seconds: float = Field(default=300.0, gt=0)
    requirements_expert_token_budget: int = Field(default=2_000_000, ge=1, le=1_000_000_000)

    # Guardrails for a single TU/ZnP comparison. Request limits are not
    # a monetary limit: individual calls can use different token volumes.
    requirements_llm_max_calls: int = Field(default=250, ge=1)
    requirements_llm_atomization_calls: int = Field(default=40, ge=0)
    requirements_semantic_atomization_enabled: bool = False
    requirements_source_recovery_enabled: bool = True
    # Legacy profile field: full comparison now shares the overall budget.
    requirements_llm_source_recovery_calls: int = Field(default=40, ge=0)
    requirements_llm_parallelism: int = Field(default=1, ge=1, le=100)
    requirements_grouped_matching_enabled: bool = False
    # New full comparisons use independent TU stage packages when grouped mode is enabled.
    requirements_stage_batching_enabled: bool = True
    # Conservative estimated full context reservation for grouped matching.
    requirements_grouped_context_tokens: int = Field(default=512_000, ge=8_000, le=900_000)
    requirements_grouped_output_target: int | None = Field(default=None, ge=1)
    # Resumable per-operation token budget (not a provider billing guarantee).
    requirements_llm_token_budget: int = Field(default=1_000_000, ge=1, le=1_000_000_000)
    # Legacy environment variable, retained for compatibility only.
    # Full comparisons no longer enforce a separate targeted phase limit.
    requirements_llm_targeted_calls: int | None = Field(default=None, ge=0)

    # Optional local semantic channel; without the model the analysis uses lexical search.
    embedding_enabled: bool = True
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embedding_batch_size: int = 32
    embedding_cache_dir: Path | None = None

    @property
    def grouped_output_target(self) -> int:
        return min(self.deepseek_max_tokens, self.requirements_grouped_output_target or self.deepseek_max_tokens)

    @property
    def new_comparison_grouped_matching(self) -> bool:
        # Keep the historical default for existing jobs without a pinned
        # grouping flag. New full background comparisons default to grouping.
        if "requirements_grouped_matching_enabled" in self.model_fields_set:
            return self.requirements_grouped_matching_enabled
        return True

    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", Path(".env")),
        extra="ignore",
    )


settings = Settings()
