"""All settings come from the environment."""
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)  # errors would print the keys

    database_url: str = "postgresql://ourtally:ourtally@127.0.0.1:55432/ourtally"
    db_pool_size: int = 20  # connections for each process
    s3_endpoint: str = "http://127.0.0.1:57070"
    s3_access_key: str = "ourtally"
    s3_secret_key: str = "ourtally-local-only"
    s3_bucket: str = "ourtally-forms"
    s3_region: str = "us-east-1"
    openrouter_api_key: str = ""
    first_pass_models: str = ""  # exactly two names with a comma. Empty: FIRST_PASS in app/workers/openrouter.py
    second_pass_models: str = ""  # empty: SECOND_PASS there
    # How much at once, and how fast: app/workers/pace.py checks these. Empty or 0 for a rate: no limit.
    preprocess_jobs: str = "2"  # at once in one worker
    first_pass_jobs: str = "14"
    second_pass_jobs: str = "6"
    preprocess_per_minute: str = "60"  # started by all workers together
    first_pass_per_minute: str = "80"
    second_pass_per_minute: str = "40"
    ai_requests_per_minute: str = "4000"  # to each model. Or model=number, with commas between
    ai_tokens_per_minute: str = "800000"
    ai_form_limit_usd: float = Field(default=0.30, gt=0, le=100, allow_inf_nan=False)  # the most one polling station form may cost
    ai_table_limit_usd: float = Field(default=2, gt=0, le=1000, allow_inf_nan=False)  # and one long table: a B or C form
    secret_key: str = "local-only"  # keys the hashes of network addresses
    turnstile_secret: str = ""  # Cloudflare's bot check for new helpers. Empty: it always passes, only when local
    turnstile_site_key: str = ""  # its public half, sent to the browser
    poll_seconds: int = Field(default=120, ge=10, le=3600)  # a page asks for new results this often when its live stream is broken
    # Passkeys only work on exactly this address. Render fills in the second name by itself
    site_url: str = Field(default="http://localhost:58000", validation_alias=AliasChoices("site_url", "render_external_url"))
    client_ip_header: str = ""  # who the visitor is, from a header that the proxy in front always writes itself. Empty: the connection
    # Our own front (frontend/worker.js) proves with this that it says who the visitor is. Empty: nobody is believed
    proxy_secret: str = ""
    search_on: bool = False  # SEARCH_ON=true: search engines may show the results pages. Off until launch
    vapid_private_key: str = ""  # signs the messages that invite helpers. Empty: no invitations
    local: bool = False  # LOCAL=true, on your own computer only: also starts with missing or well-known secrets

    def ready_for_the_public(self) -> None:
        """Only the API calls this: the workers never get these secrets."""
        if self.local:
            return
        wrong = {
            "SECRET_KEY must be set, with at least 32 characters": len(self.secret_key) < 32,
            "TURNSTILE_SECRET must be set": not self.turnstile_secret,
            "TURNSTILE_SITE_KEY must be set": not self.turnstile_site_key,
            "PROXY_SECRET must have at least 32 characters, or stay empty": 0 < len(self.proxy_secret) < 32,
            "SITE_URL must be the public https address": not self.site_url.startswith("https://"),
        }
        if any(wrong.values()):
            raise ValueError("Set LOCAL=true on your own computer. In public: " + "; ".join(text for text, bad in wrong.items() if bad))


settings = Settings()
