from pathlib import Path
from typing import Literal

from pydantic import Field, HttpUrl, PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=Path(__file__).resolve().parents[2] / ".env",
                                      extra="ignore")

    target_mode: Literal["mock", "live"] = "mock"
    fast_model: str = "fast"
    reasoning_model: str = "reasoning"
    max_steps: PositiveInt = 12
    token_budget: PositiveInt = 24000
    deadline_seconds: PositiveInt = 120
    mysql_host: str = "localhost"
    mysql_port: PositiveInt = 3306
    mysql_user: str = "opsgraph_ro"
    mysql_password: SecretStr = SecretStr("")
    prometheus_url: HttpUrl = HttpUrl("http://localhost:9090")
    jaeger_url: HttpUrl = HttpUrl("http://localhost:16686")
    git_repo: Path = Path(".")
    mock_scenario: Literal["l1_order_npe", "l2_mysql_slow_lock", "l3_mq_cascade_noise"] = "l1_order_npe"
    docker_host: str = ""
    sandbox_image: str = "opsgraph-sandbox:1"
    artifact_dir: Path = Path("artifacts")

    llm_base_url: HttpUrl = HttpUrl("https://api.openai.com/v1")
    llm_api_key: SecretStr = SecretStr("")
    llm_enable_thinking: bool | None = None
    checkpoint_db: str = "opsgraph.sqlite"
    memory_db: Path = Path("opsgraph_memory.sqlite")
    post_fix_wait_seconds: int = Field(default=30, ge=0)
    max_reverify_reentries: int = Field(default=1, ge=0)
    memory_min_confidence: float = Field(default=0.65, ge=0, le=1)
    memory_min_trust: float = Field(default=0.4, ge=0, le=1)
    memory_min_score: float = Field(default=0.45, ge=0, le=1)

    graph_mode: Literal["single", "multi_agent", "adaptive"] = "single"
    correlation_window_seconds: PositiveInt = 60
    correlation_db: Path = Path("opsgraph_correlation.sqlite")

    trace_db: Path | None = None
    langfuse_public_key: str = ""
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_host: str = "https://cloud.langfuse.com"
    fast_model_cost_per_1k: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    reasoning_model_cost_per_1k: float = Field(default=0.0, ge=0, allow_inf_nan=False)

    @property
    def trace_path(self) -> Path:
        return self.trace_db or Path(self.checkpoint_db).parent / "opsgraph_traces.sqlite"

    @property
    def memory_path(self) -> Path:
        if "memory_db" not in self.model_fields_set:
            return Path(self.checkpoint_db).parent / self.memory_db
        return self.memory_db
