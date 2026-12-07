from datetime import datetime

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    # LLM - swap providers with one env var; no code change needed.
    llm_provider: str = "gemini"            # gemini | groq
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"  # override via GEMINI_MODEL when you bump versions
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"

    # Supabase - Postgres only (files go to local disk or R2, see storage_backend)
    database_url: str = "postgresql+asyncpg://user:pass@host:5432/postgres"

    # File storage: "local" (disk, needs a persistent volume) or "r2" (any S3-compatible
    # store - Cloudflare R2, Supabase Storage, MinIO...). The R2_* names are historical;
    # they hold the credentials whichever provider you point STORAGE_ENDPOINT_URL at.
    storage_backend: str = "local"          # local | r2
    storage_dir: str = "uploaded_files"     # local backend: where slips are written
    storage_endpoint_url: str = ""          # e.g. https://<ref>.supabase.co/storage/v1/s3
    storage_region: str = "auto"            # R2 wants "auto"; Supabase wants its real region
    r2_account_id: str = ""                 # only used to build the default R2 endpoint
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = "taxbot-docs"

    # Optional address verification (LocationIQ). Empty = skip (postal-code check only).
    geocode_api_key: str = ""

    # WhatsApp - Meta Cloud API (app-level; per-firm token lives on the Tenant row)
    verify_token: str = "changeme"
    app_secret: str = ""
    graph_api_version: str = "v21.0"
    # Staff alerts go out as this pre-approved template so they arrive even when the staff phone
    # hasn't messaged the bot in 24h (plain text is blocked then). Must match WhatsApp Manager
    # exactly: name, and the language code the template was created in (it is "en", not "en_US").
    staff_alert_template: str = "staff_alert"
    staff_alert_language: str = "en"

    # Google Drive copy of each finished client file (off until both are set and Ravi has
    # clicked Connect on the dashboard). The redirect URI must match, character for character,
    # the one registered on the OAuth client in Google Cloud - override GOOGLE_REDIRECT_URI if
    # the Render domain ever changes.
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "https://whatsapp-ai-chatbot-mq6g.onrender.com/api/admin/drive/callback"

    # Admin dashboard
    admin_password: str = "changeme"

    # Filing year. Leave TAX_YEAR unset to auto-derive (advances every Jan 1, no yearly edits);
    # set TAX_YEAR to pin a specific year. All {year} prompts, the landing/"filed last year"
    # questions (year-1), and slip matching follow this one value.
    tax_year_override: int = Field(default=0, validation_alias="TAX_YEAR")

    @property
    def tax_year(self) -> int:
        # A tax year can only be filed once it has ended, so the year being filed all through
        # 2026 is 2025. Rolls over on Jan 1, when the next year's slips start arriving.
        return self.tax_year_override or datetime.now().year - 1

    # Firm e-Transfer address shown to clients at payment (from the client's checklist cards).
    etransfer_email: str = "raviaccuratetax@gmail.com"

    # SIN encryption at rest (Fernet key). Generate one with:
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    # Empty = SINs stored in plaintext (dev only). Back up this key - losing it loses the SINs.
    sin_encryption_key: str = ""


settings = Settings()
