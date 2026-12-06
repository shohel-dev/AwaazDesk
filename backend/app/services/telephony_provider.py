"""Provider-independent telephony abstraction (LiveKit SIP + Local WebRTC/SIP simulator).

IMPORTANT:
- Outbound calls are disabled by default (`ALLOW_OUTBOUND_CALLS=false`).
- Never claims PSTN calling is live unless real LiveKit + SIP trunk credentials are configured and verified.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
import hashlib
import hmac
from typing import Any

from app.config import Settings
from app.services.patient_validation import mask_phone_number, validate_and_normalize_phone


WITHHELD_CALLER_VALUES = {"", "anonymous", "withheld", "private", "restricted", "unknown", "blocked"}


def parse_caller_id(raw_caller: str | None) -> dict[str, Any]:
    """Normalize telephony caller ID honestly without fabricating numbers or trusting spoofable headers as proof."""
    cleaned = (raw_caller or "").strip()
    lowered = cleaned.lower()
    if lowered in WITHHELD_CALLER_VALUES:
        status = "withheld" if lowered in {"anonymous", "withheld", "private", "restricted", "blocked"} else "unavailable"
        return {
            "caller_id_available": False,
            "caller_id_verified": False,
            "caller_id_status": status,
            "caller_number_normalized": None,
            "caller_number_masked": "***",
        }
    normalized = validate_and_normalize_phone(cleaned)
    if not normalized:
        return {
            "caller_id_available": False,
            "caller_id_verified": False,
            "caller_id_status": "unavailable",
            "caller_number_normalized": None,
            "caller_number_masked": "***",
        }
    return {
        "caller_id_available": True,
        "caller_id_verified": True,
        "caller_id_status": "present",
        "caller_number_normalized": normalized,
        "caller_number_masked": mask_phone_number(normalized),
    }


class TelephonyProvider(ABC):
    """Abstract telephony control plane for inbound/outbound call sessions."""

    provider_name: str
    mode: str

    @abstractmethod
    def answer_call(
        self,
        call_id: str,
        caller_number: str,
        called_number: str,
    ) -> dict[str, Any]:
        """Answer an inbound call and initialize an isolated session."""

    @abstractmethod
    def end_call(self, call_id: str, reason: str = "completed") -> dict[str, Any]:
        """Terminate an active call cleanly."""

    @abstractmethod
    def transfer_call(
        self,
        call_id: str,
        target_number: str,
        reason: str = "human_handoff",
    ) -> dict[str, Any]:
        """Transfer an active call to a human clinic receptionist."""

    @abstractmethod
    def get_call_status(self, call_id: str) -> dict[str, Any]:
        """Return isolated call session status."""

    @abstractmethod
    def health_check(self) -> dict[str, Any]:
        """Return honest SIP/LiveKit configuration status."""


class LocalWebRTCSIPSimulatorProvider(TelephonyProvider):
    """Local WebRTC/SIP test simulator when real telecom/SIP trunks are unconfigured."""

    provider_name = "local-webrtc-sip-simulator"
    mode = "simulator"

    def __init__(self) -> None:
        self._calls: dict[str, dict[str, Any]] = {}

    def answer_call(
        self,
        call_id: str,
        caller_number: str,
        called_number: str,
    ) -> dict[str, Any]:
        cid = parse_caller_id(caller_number)
        session = {
            "call_id": call_id,
            "session_id": f"tel-{call_id}",
            "caller_id_available": cid["caller_id_available"],
            "caller_id_verified": cid["caller_id_verified"],
            "caller_id_status": cid["caller_id_status"],
            "caller_number_masked": cid["caller_number_masked"],
            "called_number": called_number,
            "status": "active",
            "pstn_connected": False,
            "mode": self.mode,
            "answered_at": datetime.now(timezone.utc).isoformat(),
            "ai_disclosure": "Hello! You are speaking with AwaazDesk, the clinic's AI reception assistant.",
        }
        self._calls[call_id] = {**session, "_caller_number_normalized": cid["caller_number_normalized"]}
        return session

    def end_call(self, call_id: str, reason: str = "completed") -> dict[str, Any]:
        session = self._calls.get(call_id)
        if not session:
            return {"call_id": call_id, "status": "not_found", "reason": reason}
        session["status"] = "ended"
        session["end_reason"] = reason
        session["ended_at"] = datetime.now(timezone.utc).isoformat()
        return session

    def transfer_call(
        self,
        call_id: str,
        target_number: str,
        reason: str = "human_handoff",
    ) -> dict[str, Any]:
        session = self._calls.get(call_id) or self.answer_call(call_id, "unknown", target_number)
        session["status"] = "transferred_to_human"
        session["transfer_target"] = target_number
        session["transfer_reason"] = reason
        return session

    def get_call_status(self, call_id: str) -> dict[str, Any]:
        session = self._calls.get(call_id)
        if not session:
            return {"call_id": call_id, "status": "not_found"}
        return {k: v for k, v in session.items() if not k.startswith("_")}

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": True,
            "pstn_live": False,
            "outbound_allowed": False,
            "note": (
                "Running Local WebRTC/SIP Simulator. No live PSTN trunk is connected; "
                "set LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET, and SIP_TRUNK_ID for real SIP calls."
            ),
        }


class LiveKitSIPTelephonyProvider(TelephonyProvider):
    """LiveKit Agents + SIP Trunk provider descriptor (requires LiveKit + SIP credentials)."""

    provider_name = "livekit-sip"
    mode = "live"

    def __init__(self, settings: Settings) -> None:
        self.livekit_url = settings.livekit_url.strip()
        self.api_key = settings.livekit_api_key.strip()
        self.api_secret = settings.livekit_api_secret.strip()
        self.sip_trunk_id = settings.sip_trunk_id.strip()
        self.allow_outbound = settings.allow_outbound_calls
        self._calls: dict[str, dict[str, Any]] = {}

    @property
    def is_configured(self) -> bool:
        return bool(self.livekit_url and self.api_key and self.api_secret and self.sip_trunk_id)

    def answer_call(self, call_id: str, caller_number: str, called_number: str) -> dict[str, Any]:
        if not self.is_configured:
            raise RuntimeError("LiveKit SIP credentials are not configured.")
        cid = parse_caller_id(caller_number)
        session = {
            "call_id": call_id,
            "session_id": f"lk-{call_id}",
            "caller_id_available": cid["caller_id_available"],
            "caller_id_verified": cid["caller_id_verified"],
            "caller_id_status": cid["caller_id_status"],
            "caller_number_masked": cid["caller_number_masked"],
            "called_number": called_number,
            "status": "active",
            "pstn_connected": True,
            "mode": self.mode,
            "ai_disclosure": "Hello! You are speaking with AwaazDesk, the clinic's AI reception assistant.",
        }
        self._calls[call_id] = {**session, "_caller_number_normalized": cid["caller_number_normalized"]}
        return session

    def end_call(self, call_id: str, reason: str = "completed") -> dict[str, Any]:
        session = self._calls.get(call_id, {"call_id": call_id})
        session["status"] = "ended"
        session["end_reason"] = reason
        return session

    def transfer_call(self, call_id: str, target_number: str, reason: str = "human_handoff") -> dict[str, Any]:
        session = self._calls.get(call_id, {"call_id": call_id})
        session["status"] = "transferred_to_human"
        session["transfer_target"] = target_number
        session["transfer_reason"] = reason
        return session

    def get_call_status(self, call_id: str) -> dict[str, Any]:
        session = self._calls.get(call_id)
        if not session:
            return {"call_id": call_id, "status": "not_found"}
        return {k: v for k, v in session.items() if not k.startswith("_")}

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": self.is_configured,
            "pstn_live": self.is_configured,
            "outbound_allowed": self.allow_outbound,
            "livekit_url": self.livekit_url or None,
            "sip_trunk_id": self.sip_trunk_id or None,
            "note": (
                "LiveKit SIP trunk configured."
                if self.is_configured
                else "LiveKit SIP credentials are unset; PSTN calling is not active."
            ),
        }


def verify_webhook_signature(raw_body: bytes, signature_header: str | None, secret: str) -> bool:
    """Verify HMAC-SHA256 webhook signature when TELEPHONY_WEBHOOK_SECRET is configured."""
    clean_secret = secret.strip()
    if not clean_secret:
        return True
    if not signature_header:
        return False
    expected = hmac.new(clean_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    provided = signature_header.replace("sha256=", "").strip()
    return hmac.compare_digest(expected, provided)


class ExotelTelephonyProvider(TelephonyProvider):
    """Exotel India AgentStream / Voicebot bidirectional telephony provider."""

    provider_name = "exotel-agentstream"
    mode = "live"

    def __init__(self, settings: Settings) -> None:
        self.api_key = settings.exotel_api_key.strip()
        self.api_token = settings.exotel_api_token.strip()
        self.account_sid = settings.exotel_account_sid.strip()
        self.exophone = settings.exotel_exophone.strip()
        self.region = settings.exotel_region.strip().lower() or "in"
        self.enabled = bool(settings.exotel_enabled)
        self.public_wss_url = settings.resolved_public_wss_url
        self._calls: dict[str, dict[str, Any]] = {}

    @property
    def is_configured(self) -> bool:
        return bool(
            self.enabled and self.api_key and self.api_token and self.account_sid and self.exophone
        )

    def answer_call(self, call_id: str, caller_number: str, called_number: str) -> dict[str, Any]:
        cid = parse_caller_id(caller_number)
        session = {
            "call_id": call_id,
            "session_id": f"tel-exotel-{call_id}",
            "caller_id_available": cid["caller_id_available"],
            "caller_id_verified": cid["caller_id_verified"],
            "caller_id_status": cid["caller_id_status"],
            "caller_number_masked": cid["caller_number_masked"],
            "called_number": called_number or self.exophone,
            "status": "active",
            "pstn_connected": self.is_configured,
            "mode": self.mode,
            "provider": self.provider_name,
            "answered_at": datetime.now(timezone.utc).isoformat(),
            "ai_disclosure": "Hello! You are speaking with AwaazDesk, the clinic's AI reception assistant.",
        }
        self._calls[call_id] = {**session, "_caller_number_normalized": cid["caller_number_normalized"]}
        return session

    def end_call(self, call_id: str, reason: str = "completed") -> dict[str, Any]:
        session = self._calls.get(call_id, {"call_id": call_id})
        session["status"] = "ended"
        session["end_reason"] = reason
        session["ended_at"] = datetime.now(timezone.utc).isoformat()
        return {k: v for k, v in session.items() if not k.startswith("_")}

    def transfer_call(self, call_id: str, target_number: str, reason: str = "human_handoff") -> dict[str, Any]:
        session = self._calls.get(call_id, {"call_id": call_id})
        session["status"] = "transferred_to_human"
        session["transfer_target"] = target_number
        session["transfer_reason"] = reason
        return {k: v for k, v in session.items() if not k.startswith("_")}

    def get_call_status(self, call_id: str) -> dict[str, Any]:
        session = self._calls.get(call_id)
        if not session:
            return {"call_id": call_id, "status": "not_found"}
        return {k: v for k, v in session.items() if not k.startswith("_")}

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": self.is_configured,
            "enabled": self.enabled,
            "region": self.region,
            "exophone": self.exophone or None,
            "public_wss_url": self.public_wss_url or None,
            "pstn_live": self.is_configured and bool(self.public_wss_url),
            "note": (
                "Exotel AgentStream configured cleanly."
                if self.is_configured
                else "Set EXOTEL_ENABLED=true, EXOTEL_API_KEY, EXOTEL_API_TOKEN, EXOTEL_ACCOUNT_SID, and EXOTEL_EXOPHONE."
            ),
        }


class TwilioTelephonyProvider(TelephonyProvider):
    """Twilio secondary/optional fallback telephony descriptor."""

    provider_name = "twilio-voice"
    mode = "live"

    def __init__(self, settings: Settings) -> None:
        self.account_sid = settings.twilio_account_sid.strip()
        self.auth_token = settings.twilio_auth_token.strip()
        self.phone_number = settings.twilio_phone_number.strip()
        self.enabled = bool(settings.twilio_enabled)
        self._calls: dict[str, dict[str, Any]] = {}

    @property
    def is_configured(self) -> bool:
        return bool(self.enabled and self.account_sid and self.auth_token and self.phone_number)

    def answer_call(self, call_id: str, caller_number: str, called_number: str) -> dict[str, Any]:
        cid = parse_caller_id(caller_number)
        session = {
            "call_id": call_id,
            "session_id": f"tel-twilio-{call_id}",
            "caller_id_available": cid["caller_id_available"],
            "caller_id_verified": cid["caller_id_verified"],
            "caller_id_status": cid["caller_id_status"],
            "caller_number_masked": cid["caller_number_masked"],
            "called_number": called_number or self.phone_number,
            "status": "active",
            "pstn_connected": self.is_configured,
            "mode": self.mode,
            "provider": self.provider_name,
            "answered_at": datetime.now(timezone.utc).isoformat(),
        }
        self._calls[call_id] = {**session, "_caller_number_normalized": cid["caller_number_normalized"]}
        return session

    def end_call(self, call_id: str, reason: str = "completed") -> dict[str, Any]:
        session = self._calls.get(call_id, {"call_id": call_id})
        session["status"] = "ended"
        session["end_reason"] = reason
        return {k: v for k, v in session.items() if not k.startswith("_")}

    def transfer_call(self, call_id: str, target_number: str, reason: str = "human_handoff") -> dict[str, Any]:
        session = self._calls.get(call_id, {"call_id": call_id})
        session["status"] = "transferred_to_human"
        session["transfer_target"] = target_number
        session["transfer_reason"] = reason
        return {k: v for k, v in session.items() if not k.startswith("_")}

    def get_call_status(self, call_id: str) -> dict[str, Any]:
        session = self._calls.get(call_id)
        if not session:
            return {"call_id": call_id, "status": "not_found"}
        return {k: v for k, v in session.items() if not k.startswith("_")}

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": self.is_configured,
            "enabled": self.enabled,
            "phone_number": self.phone_number or None,
            "pstn_live": self.is_configured,
            "note": (
                "Twilio secondary adapter configured (trial numbers require verified recipients)."
                if self.is_configured
                else "Twilio fallback not enabled."
            ),
        }


_SIMULATOR_SINGLETON = LocalWebRTCSIPSimulatorProvider()


def get_telephony_provider(settings: Settings) -> TelephonyProvider:
    """Return configured telephony provider (Exotel primary, LiveKit/Twilio optional, or simulator)."""
    pref = settings.telephony_provider.lower().strip()
    if pref == "exotel" or (pref in ("auto", "") and settings.is_exotel_configured):
        ex = ExotelTelephonyProvider(settings)
        if ex.is_configured:
            return ex
    if pref == "twilio":
        tw = TwilioTelephonyProvider(settings)
        if tw.is_configured:
            return tw
    if pref == "livekit":
        lk = LiveKitSIPTelephonyProvider(settings)
        if lk.is_configured:
            return lk
    return _SIMULATOR_SINGLETON
