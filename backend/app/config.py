"""Application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"
BACKEND_ENV = Path(__file__).resolve().parents[1] / ".env"


class Settings(BaseSettings):
    """Runtime configuration for AwaazDesk API."""

    app_name: str = "AwaazDesk API"
    app_version: str = "0.2.0"
    app_env: str = "development"
    demo_mode: bool = True
    clinic_timezone: str = "Asia/Kolkata"

    backend_host: str = "127.0.0.1"
    backend_port: int = 8000
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    database_url: str = "sqlite:///./awaazdesk.db"

    llm_provider: str = "demo"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    # Deployment Mode A ("central" primary) vs Mode B ("local" hardware-gated)
    deployment_mode: str = "central"
    local_max_ram_budget_gb: float = 2.5

    # Voice / optional ASR & TTS providers (disabled unless explicitly configured)
    asr_provider: str = "browser"
    sarvam_api_key: str = ""
    sarvam_base_url: str = "https://api.sarvam.ai"
    sarvam_asr_model: str = "saaras:v4"
    sarvam_asr_ws_path: str = "/speech-to-text-realtime/ws"
    sarvam_asr_stream_type: str = "fast"
    sarvam_asr_sample_rate: int = 16000
    sarvam_asr_vad_signals: bool = True
    sarvam_asr_high_vad_sensitivity: bool = True
    sarvam_tts_model: str = "bulbul:v4-flash"
    sarvam_tts_speaker: str = ""
    central_asr_url: str = ""
    local_whisper_url: str = ""
    tts_provider: str = "browser"
    central_tts_url: str = ""
    local_tts_url: str = ""

    # Telephony (Exotel AgentStream primary, Twilio optional fallback, Local Simulator when unset)
    telephony_provider: str = "local_simulator"
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    sip_trunk_id: str = ""
    telephony_webhook_secret: str = ""
    allow_outbound_calls: bool = False

    # Exotel Primary Telephony + SMS (Official India endpoints)
    exotel_api_key: str = ""
    exotel_api_token: str = ""
    exotel_account_sid: str = ""
    exotel_exophone: str = ""
    exotel_region: str = "in"
    exotel_enabled: bool = False
    exotel_sms_sender_id: str = ""
    exotel_dlt_entity_id: str = ""
    exotel_dlt_template_id: str = ""
    exotel_sms_template: str = ""
    exotel_stream_sample_rate: int = 16000

    # Public Tunnel / Callback URLs for Exotel Voicebot WSS
    public_base_url: str = ""
    public_wss_url: str = ""

    # SMS Provider Selection ("exotel" | "twilio" | "disabled")
    sms_provider: str = "exotel"

    # Twilio Secondary / Optional Fallback (respect trial verified-number limits)
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_phone_number: str = ""
    twilio_enabled: bool = False

    # Shared integration HTTP settings
    integration_timeout_seconds: float = 12.0
    integration_max_retries: int = 2

    # Olostep
    olostep_api_key: str = ""
    olostep_base_url: str = "https://api.olostep.com/v1"
    olostep_cache_ttl_minutes: int = 1440

    # Crustdata
    crustdata_api_key: str = ""
    crustdata_base_url: str = "https://api.crustdata.com"
    crustdata_api_version: str = "2025-11-01"

    # Cyberwave
    cyberwave_api_key: str = ""
    cyberwave_base_url: str = ""
    cyberwave_environment_id: str = ""
    cyberwave_twin_asset_key: str = ""
    cyberwave_twin_id: str = ""

    # Bitsbee Ops MCP
    bitsbee_mcp_url: str = ""
    bitsbee_api_token: str = ""

    model_config = SettingsConfigDict(
        env_file=(str(ROOT_ENV), str(BACKEND_ENV)),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def cors_origin_list(self) -> list[str]:
        """Parse comma-separated CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_gemini_configured(self) -> bool:
        """Whether live Gemini integration is selected and has a key."""
        return self.llm_provider.lower() == "gemini" and bool(self.gemini_api_key.strip())

    @property
    def sarvam_ws_base_url(self) -> str:
        """Convert sarvam_base_url HTTP(S) scheme into WS(S) base URL."""
        base = self.sarvam_base_url.rstrip("/")
        if base.startswith("https://"):
            return "wss://" + base[len("https://"):]
        if base.startswith("http://"):
            return "ws://" + base[len("http://"):]
        return base

    @property
    def is_olostep_configured(self) -> bool:
        """Whether live Olostep API key is provided."""
        return bool(self.olostep_api_key.strip())

    @property
    def is_crustdata_configured(self) -> bool:
        """Whether live Crustdata API key is provided."""
        return bool(self.crustdata_api_key.strip())

    @property
    def is_cyberwave_configured(self) -> bool:
        """Whether live Cyberwave API key is provided."""
        return bool(self.cyberwave_api_key.strip())

    @property
    def is_bitsbee_configured(self) -> bool:
        """Whether Bitsbee Ops MCP endpoint is configured."""
        return bool(self.bitsbee_mcp_url.strip())

    @property
    def exotel_api_base_url(self) -> str:
        """Return official Exotel REST API base URL by region ('in' -> Mumbai, 'sg'/'singapore' -> Singapore)."""
        region = self.exotel_region.strip().lower()
        if region in {"sg", "singapore"}:
            return "https://api.exotel.com"
        return "https://api.in.exotel.com"

    @property
    def is_exotel_configured(self) -> bool:
        """Whether Exotel account credentials and ExoPhone are configured and enabled."""
        return bool(
            self.exotel_enabled
            and self.exotel_api_key.strip()
            and self.exotel_api_token.strip()
            and self.exotel_account_sid.strip()
            and self.exotel_exophone.strip()
        )

    @property
    def is_exotel_sms_configured(self) -> bool:
        """Whether Exotel SMS API credentials + Sender ID are configured."""
        return bool(
            self.exotel_enabled
            and self.exotel_api_key.strip()
            and self.exotel_api_token.strip()
            and self.exotel_account_sid.strip()
            and self.exotel_sms_sender_id.strip()
        )

    @property
    def is_twilio_configured(self) -> bool:
        """Whether optional secondary Twilio credentials are configured and enabled."""
        return bool(
            self.twilio_enabled
            and self.twilio_account_sid.strip()
            and self.twilio_auth_token.strip()
            and self.twilio_phone_number.strip()
        )

    @property
    def resolved_public_wss_url(self) -> str:
        """Return configured PUBLIC_WSS_URL or derive Exotel AgentStream WSS URL from PUBLIC_BASE_URL."""
        if self.public_wss_url.strip():
            return self.public_wss_url.strip()
        base = self.public_base_url.strip().rstrip("/")
        if not base:
            return ""
        if base.startswith("https://"):
            ws_base = "wss://" + base[len("https://"):]
        elif base.startswith("http://"):
            ws_base = "ws://" + base[len("http://"):]
        else:
            ws_base = base
        return f"{ws_base}/api/telephony/exotel/ws?sample-rate={int(self.exotel_stream_sample_rate)}"


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
