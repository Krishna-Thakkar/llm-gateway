"""Settings for every service, read from environment variables."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

Provider = Literal["openai", "anthropic", "gemini", "groq"]


class Settings(BaseSettings):
    """All settings with their defaults. A service uses only the ones it needs."""

    model_config = SettingsConfigDict(extra="ignore")

    redis_url: str = "redis://localhost:6380/0"
    redis_timeout_seconds: float = 0.5
    redis_max_connections: int = 50
    database_url: str = "postgresql+asyncpg://tomato:tomato@localhost:5433/tomato"

    # Providers in use, separated by commas. The gateway and the control plane must agree on it.
    providers: str = "openai,anthropic,gemini,groq"
    openai_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    groq_api_key: SecretStr = SecretStr("")
    # When set, every provider call goes to the mock service at this address.
    mock_providers_url: str = ""

    connect_timeout_seconds: float = 2
    first_token_timeout_seconds: float = 15
    chunk_timeout_seconds: float = 35
    response_timeout_seconds: float = 60
    total_timeout_seconds: float = 120

    max_attempts: int = 5
    retry_pause_min_seconds: float = 0.1
    retry_pause_max_seconds: float = 0.3
    # A provider that asks for a longer pause than this is left for another one.
    retry_after_max_seconds: float = 1

    # The breaker opens when both the number and the share of failures in the window are reached.
    breaker_window_seconds: float = 30
    breaker_min_failures: int = 5
    breaker_failure_rate: float = 0.5
    # It also opens after this many failures with no good result between them. After many good
    # results, the share alone would notice an outage late.
    breaker_failures_in_a_row: int = 10
    breaker_cooldown_seconds: float = 20
    breaker_max_cooldown_seconds: float = 120
    breaker_probes_to_close: int = 2
    # How long a probe may take before another worker may send one.
    breaker_probe_seconds: float = 30
    breaker_refresh_seconds: float = 1

    # Share of the newest value in the average time to first token.
    latency_weight: float = 0.2
    latency_idle_seconds: float = 300

    rate_limit_window_seconds: float = 60
    # When the budget of a request that was never settled is free again. No request lasts this long.
    reservation_seconds: float = 300
    # The market rate on 25 December 2026 was 92.87.
    inr_per_usd: Decimal = Decimal(93)
    # Protects the provider accounts, whatever the teams are allowed to spend.
    platform_daily_budget_inr: int = 200
    platform_refresh_seconds: float = 1

    # Traces waiting in a gateway's memory. When it is full, new ones are dropped and counted.
    trace_queue_size: int = 10_000
    trace_batch_size: int = 500
    # Traces waiting in Redis. Above this the oldest are lost, so that they cannot fill its memory.
    trace_stream_length: int = 50_000
    # The pause after Redis or Postgres did not take a batch.
    trace_retry_seconds: float = 1

    # Small models that look for blocked topics. The fastest one is asked first.
    topic_models: str = "gpt-6-luna,claude-haiku-5-5,gemini-3.5-flash-lite,openai/gpt-oss-20b"
    # After this the request goes on, and its trace says that the check failed.
    topic_timeout_seconds: float = 2
    topic_verdicts_kept: int = 10_000

    # The semantic cache. `make model` downloads the model.
    embedding_model_dir: Path = Path("models/potion-multilingual-128M")
    # Entries that are compared with a new question, nearest first.
    cache_candidates: int = 5
    # Answers kept for one scope. Above this, the one that ends first makes room.
    cache_max_entries: int = 10_000
    # Longer questions are rarely asked twice, and a long history is slow to hash.
    cache_max_question_length: int = 2000
    cache_max_prompt_tokens: int = 10_000

    max_requests_in_flight: int = 300
    max_body_bytes: int = 4_000_000
    # Larger requests are searched for personal data in a thread, so that they delay nobody else.
    redact_inline_bytes: int = 50_000
    default_max_output_tokens: int = 4096
    config_refresh_seconds: float = 5

    config_republish_seconds: float = 30

    # Logins for the admin UI. A user without a password does not exist.
    admin_email: str = ""
    admin_password: SecretStr = SecretStr("")
    viewer_email: str = ""
    viewer_password: SecretStr = SecretStr("")
    session_seconds: int = 24 * 3600
    # Tries allowed from one address before it has to wait until the window is over.
    login_tries: int = 10
    login_window_seconds: int = 900

    # Where the job worker and the refund agent send their requests, like every other app.
    gateway_url: str = "http://localhost:8000"
    job_poll_seconds: float = 1
    # Questions of a run that are asked at the same time.
    eval_parallel: int = 4
    # Each pause is twice as long as the one before. Together they are longer than a minute, because
    # many providers count requests per minute.
    eval_tries: int = 8
    eval_max_pause_seconds: float = 30
    eval_max_output_tokens: int = 2048
    # Longer than any run takes. The worker removes the key at the end of a run.
    eval_key_seconds: int = 6 * 3600
    eval_rpm: int = 600
    eval_judge_model: str = "gpt-6-luna"
    # How often a run looks for its last traces before it is closed without them.
    eval_trace_checks: int = 10
    eval_team_budget_inr: int = 50

    # Shadow traffic. Copies wait in Redis, and above this number the oldest are lost.
    shadow_stream_length: int = 1000
    # Larger requests are not copied, so that the copies cannot fill the memory of Redis.
    shadow_max_input_tokens: int = 16_000
    # Copies that are answered at the same time.
    shadow_parallel: int = 4
    shadow_rpm: int = 600
    # Longer than a few copies take. The worker removes the key when it has their answers.
    shadow_key_seconds: int = 600
    shadow_team_budget_inr: int = 50

    # The refund agent. It is an app like any other, so it has an ordinary key. The control plane
    # creates its team when a key is set.
    agent_api_key: SecretStr = SecretStr("")
    agent_team_budget_inr: int = 100
    agent_rpm: int = 120
    # Calls to a model for one message of a customer. After that, a person takes over.
    agent_max_steps: int = 6
    agent_max_output_tokens: int = 1024
    # Refunds above the limit or after this time need a person.
    agent_refund_limit_inr: int = 1000
    agent_refund_hours: int = 24

    # The MCP server. Clients send this token, and it logs in to the control plane as the viewer.
    mcp_token: SecretStr = SecretStr("")
    control_url: str = "http://localhost:8001"
    control_timeout_seconds: float = 10

    playground_key_seconds: int = 3600
    playground_rpm: int = 60

    enable_test_hooks: bool = False
    test_team_rpm: int = 600
    test_team_budget_inr: int = 50
    test_teams_per_ip_per_hour: int = 200

    @property
    def provider_names(self) -> list[str]:
        """The providers in use, in the order they were listed."""
        return [name.strip() for name in self.providers.split(",") if name.strip()]

    @property
    def topic_model_names(self) -> list[str]:
        """The models that look for blocked topics."""
        return [name.strip() for name in self.topic_models.split(",") if name.strip()]


@lru_cache
def get_settings() -> Settings:
    """Read the environment once per process."""
    return Settings()
