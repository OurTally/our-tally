"""All settings come from the environment."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://ourtally:ourtally@127.0.0.1:55432/ourtally"
    s3_endpoint: str = "http://127.0.0.1:57070"
    s3_access_key: str = "ourtally"
    s3_secret_key: str = "ourtally-local-only"
    s3_bucket: str = "ourtally-forms"
    s3_region: str = "us-east-1"
    openrouter_api_key: str = ""
    secret_key: str = "local-only"  # keys the hashes of network addresses
    turnstile_secret: str = ""


settings = Settings()
