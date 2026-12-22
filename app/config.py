from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import SecretStr

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env",extra="ignore")
    database_url: str = "sqlite:///./billing.db"
    stripe_secret_key: SecretStr = SecretStr("")
    stripe_webhook_secret: SecretStr = SecretStr("")
    stripe_price_id_pro: str = ""
    public_base_url: str = "http://localhost:8000"
    log_level: str = "INFO"

settings = Settings()