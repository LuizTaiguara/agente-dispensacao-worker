"""Configuração do worker — lê do ambiente (.env em dev, fly secrets em prod).

Nomes de var espelham o duquexpress onde aplicável (OPENROUTER_*, LLM_*) pra
reusar a convenção de quem conhece o duque.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # IMAP (caixa Gmail do grupo — Plano A, ADR-0004)
    imap_host: str = "imap.gmail.com"
    imap_user: str = ""
    imap_pass: str = ""
    imap_folder: str = "INBOX"

    # Backend de estoque
    backend_base_url: str = "http://localhost:3000"
    agente_token: str = ""

    # LLM via OpenRouter
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model: str = "anthropic/claude-sonnet-4.6"
    llm_fallback_model: str = "anthropic/claude-haiku-4.5"
    llm_timeout_seconds: float = 30.0

    # Loop / limites
    poll_interval_seconds: int = 180
    max_emails_per_poll: int = 50
    body_max_chars: int = 8000
    run_once: bool = False


settings = Settings()
