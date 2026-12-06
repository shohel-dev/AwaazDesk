"""Provider-independent SMS confirmation adapters (Exotel India primary + Twilio optional fallback).

IMPORTANT:
- SMS confirmations are ONLY sent after explicit booking confirmation commits to SQLite.
- Never sends duplicate confirmations (idempotency via SmsDeliveryLog.idempotency_key & appointment_id).
- Never sends through both Exotel and Twilio for the same booking.
- Safe demo separation: when DEMO_MODE=true and not a live PSTN telephony session, real SMS is skipped cleanly.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import SmsDeliveryLog
from app.services.patient_validation import mask_phone_number, validate_and_normalize_phone

logger = logging.getLogger(__name__)


class SMSProviderError(RuntimeError):
    """Raised when an upstream SMS provider rejects or fails to queue a message."""


def format_e164_india(phone: str) -> str:
    """Normalize valid 10-digit Indian mobile number into E.164 (+91XXXXXXXXXX)."""
    norm = validate_and_normalize_phone(phone)
    if not norm:
        raise ValueError("Cannot send SMS: invalid recipient phone number.")
    if norm.startswith("+"):
        return norm
    return f"+91{norm}"


def format_booking_confirmation_sms(
    *,
    patient_name: str,
    doctor_name: str,
    appointment_date: str,
    time_slot: str,
    booking_reference: str,
    token_number: str | None,
    clinic_name: str,
    clinic_phone: str,
    custom_template: str = "",
) -> str:
    """Build concise confirmation text using configured DLT template or safe clinic summary."""
    spoken_clinic = re.sub(r"\s*\(Demo\)\s*$", "", clinic_name).strip() or clinic_name
    ref_part = f"{booking_reference}" + (f" (Token {token_number})" if token_number else "")
    if custom_template.strip():
        mapping = {
            "patient_name": patient_name,
            "doctor_name": doctor_name,
            "appointment_date": appointment_date,
            "time_slot": time_slot,
            "booking_reference": booking_reference,
            "token_number": token_number or "-",
            "clinic_name": spoken_clinic,
            "clinic_phone": clinic_phone,
        }
        try:
            return custom_template.strip().format(**mapping)[:1000]
        except Exception:
            pass
    return (
        f"Confirmed: {patient_name}, appt with {doctor_name} on {appointment_date} at {time_slot}. "
        f"Ref: {ref_part}. {spoken_clinic}. To cancel/reschedule call {clinic_phone}."
    )


class SMSProvider(ABC):
    """Provider-independent outbound SMS interface."""

    provider_name: str

    @abstractmethod
    def send_sms(
        self,
        *,
        to_number: str,
        body: str,
        custom_ref: str = "",
    ) -> dict[str, Any]:
        """Dispatch SMS synchronously via provider REST API and return normalized result."""

    @abstractmethod
    def health_check(self) -> dict[str, Any]:
        """Return honest configuration and trial restriction metadata (no secrets)."""


class ExotelSMSProvider(SMSProvider):
    """Exotel SMS API v1 adapter (India Mumbai cluster api.in.exotel.com, TRAI DLT aware)."""

    provider_name = "exotel"

    def __init__(self, settings: Settings) -> None:
        self.api_key = settings.exotel_api_key.strip()
        self.api_token = settings.exotel_api_token.strip()
        self.account_sid = settings.exotel_account_sid.strip()
        self.sender_id = settings.exotel_sms_sender_id.strip()
        self.dlt_entity_id = settings.exotel_dlt_entity_id.strip()
        self.dlt_template_id = settings.exotel_dlt_template_id.strip()
        self.base_url = settings.exotel_api_base_url.rstrip("/")
        self.enabled = bool(settings.exotel_enabled)
        self.timeout_seconds = max(1.0, float(settings.integration_timeout_seconds))

    @property
    def is_configured(self) -> bool:
        return bool(
            self.enabled and self.api_key and self.api_token and self.account_sid and self.sender_id
        )

    def send_sms(
        self,
        *,
        to_number: str,
        body: str,
        custom_ref: str = "",
    ) -> dict[str, Any]:
        if not self.is_configured:
            raise SMSProviderError(
                "Exotel SMS is not configured (requires EXOTEL_ENABLED=true, EXOTEL_API_KEY, "
                "EXOTEL_API_TOKEN, EXOTEL_ACCOUNT_SID, and DLT Sender ID EXOTEL_SMS_SENDER_ID)."
            )
        to_e164 = format_e164_india(to_number)
        endpoint = f"{self.base_url}/v1/Accounts/{self.account_sid}/Sms/send"
        form_data: dict[str, str] = {
            "From": self.sender_id,
            "To": to_e164,
            "Body": body,
            "SmsType": "transactional",
        }
        if self.dlt_entity_id:
            form_data["DltEntityId"] = self.dlt_entity_id
        if self.dlt_template_id:
            form_data["DltTemplateId"] = self.dlt_template_id
        if custom_ref:
            form_data["CustomField"] = custom_ref[:80]

        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.post(
                    endpoint,
                    auth=(self.api_key, self.api_token),
                    data=form_data,
                )
        except httpx.TimeoutException as exc:
            raise SMSProviderError("Exotel SMS API request timed out.") from exc
        except httpx.RequestError as exc:
            raise SMSProviderError(f"Exotel SMS network error: {exc.__class__.__name__}") from exc

        if response.status_code in (401, 403):
            raise SMSProviderError(f"Exotel SMS authentication failed (HTTP {response.status_code}).")
        if response.status_code >= 400:
            detail = _extract_exotel_error(response.text) or response.text[:220]
            raise SMSProviderError(f"Exotel SMS rejected (HTTP {response.status_code}): {detail}")

        msg_id, msg_status = _parse_exotel_sms_response(response.text)
        return {
            "provider": self.provider_name,
            "message_id": msg_id,
            "status": msg_status or "queued",
        }

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "configured": self.is_configured,
            "enabled": self.enabled,
            "region_endpoint": f"{self.base_url}/v1/Accounts/<AccountSid>/Sms/send",
            "sender_id_set": bool(self.sender_id),
            "dlt_entity_set": bool(self.dlt_entity_id),
            "dlt_template_set": bool(self.dlt_template_id),
            "trial_note": (
                "Exotel India SMS requires TRAI DLT Entity ID, approved Sender ID, and approved Content Template "
                "for custom transactional messages (or KYC-verified trial sandbox recipients)."
            ),
        }


class TwilioSMSProvider(SMSProvider):
    """Twilio REST API optional fallback SMS adapter (respects trial verified-recipient limits)."""

    provider_name = "twilio"

    def __init__(self, settings: Settings) -> None:
        self.account_sid = settings.twilio_account_sid.strip()
        self.auth_token = settings.twilio_auth_token.strip()
        self.from_number = settings.twilio_phone_number.strip()
        self.enabled = bool(settings.twilio_enabled)
        self.timeout_seconds = max(1.0, float(settings.integration_timeout_seconds))

    @property
    def is_configured(self) -> bool:
        return bool(self.enabled and self.account_sid and self.auth_token and self.from_number)

    def send_sms(
        self,
        *,
        to_number: str,
        body: str,
        custom_ref: str = "",
    ) -> dict[str, Any]:
        _ = custom_ref
        if not self.is_configured:
            raise SMSProviderError(
                "Twilio SMS is not configured (requires TWILIO_ENABLED=true, TWILIO_ACCOUNT_SID, "
                "TWILIO_AUTH_TOKEN, and TWILIO_PHONE_NUMBER)."
            )
        to_e164 = format_e164_india(to_number)
        endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{self.account_sid}/Messages.json"
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.post(
                    endpoint,
                    auth=(self.account_sid, self.auth_token),
                    data={"From": self.from_number, "To": to_e164, "Body": body},
                )
        except httpx.TimeoutException as exc:
            raise SMSProviderError("Twilio SMS API request timed out.") from exc
        except httpx.RequestError as exc:
            raise SMSProviderError(f"Twilio SMS network error: {exc.__class__.__name__}") from exc

        if response.status_code in (401, 403):
            raise SMSProviderError(f"Twilio SMS authentication failed (HTTP {response.status_code}).")
        if response.status_code >= 400:
            err_msg = response.text[:220]
            try:
                err_msg = str(response.json().get("message") or err_msg)
            except Exception:
                pass
            raise SMSProviderError(f"Twilio SMS rejected (HTTP {response.status_code}): {err_msg}")

        data = response.json()
        return {
            "provider": self.provider_name,
            "message_id": data.get("sid"),
            "status": str(data.get("status") or "queued"),
        }

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "configured": self.is_configured,
            "enabled": self.enabled,
            "trial_note": (
                "Twilio 30-day trial accounts can ONLY send SMS to OTP-verified recipient numbers "
                "and may prepend trial indicators or restrict custom message bodies."
            ),
        }


def _parse_exotel_sms_response(raw_text: str) -> tuple[str | None, str | None]:
    txt = (raw_text or "").strip()
    if txt.startswith("{"):
        try:
            import json

            data = json.loads(txt)
            sms_obj = data.get("SMSMessage") or data
            return sms_obj.get("Sid"), sms_obj.get("Status")
        except Exception:
            return None, None
    try:
        root = ET.fromstring(txt)
        sid_el = root.find(".//Sid")
        st_el = root.find(".//Status")
        return (
            sid_el.text.strip() if sid_el is not None and sid_el.text else None,
            st_el.text.strip() if st_el is not None and st_el.text else None,
        )
    except Exception:
        return None, None


def _extract_exotel_error(raw_text: str) -> str | None:
    txt = (raw_text or "").strip()
    if not txt:
        return None
    if txt.startswith("{"):
        try:
            import json

            data = json.loads(txt)
            rest_ex = data.get("RestException") or data
            return str(rest_ex.get("Message") or rest_ex.get("detail") or "")[:200] or None
        except Exception:
            return None
    try:
        root = ET.fromstring(txt)
        msg_el = root.find(".//Message")
        return msg_el.text.strip()[:200] if msg_el is not None and msg_el.text else None
    except Exception:
        return None


def send_booking_confirmation_sms(
    db: Session,
    settings: Settings,
    *,
    appointment_id: int,
    patient_name: str,
    patient_phone: str,
    doctor_name: str,
    appointment_date: str,
    time_slot: str,
    booking_reference: str,
    token_number: str | None,
    clinic_name: str,
    clinic_phone: str,
    idempotency_key: str | None = None,
    is_live_telephony: bool = False,
) -> dict[str, Any]:
    """Dispatch post-commit appointment SMS idempotently without duplicating across providers."""
    sms_idem = f"sms:{idempotency_key or f'appt-{appointment_id}'}"

    existing = db.scalar(
        select(SmsDeliveryLog).where(
            (SmsDeliveryLog.idempotency_key == sms_idem)
            | (
                (SmsDeliveryLog.appointment_id == appointment_id)
                & (SmsDeliveryLog.status.in_(["queued", "sent"]))
            )
        )
    )
    if existing:
        return {
            "status": existing.status,
            "provider": existing.provider,
            "message_id": existing.provider_message_id,
            "detail": existing.error_detail or "Idempotent SMS replay (already logged).",
            "idempotent_replay": True,
        }

    masked_to = mask_phone_number(patient_phone)
    body_text = format_booking_confirmation_sms(
        patient_name=patient_name,
        doctor_name=doctor_name,
        appointment_date=appointment_date,
        time_slot=time_slot,
        booking_reference=booking_reference,
        token_number=token_number,
        clinic_name=clinic_name,
        clinic_phone=clinic_phone,
        custom_template=settings.exotel_sms_template,
    )

    sms_pref = settings.sms_provider.strip().lower()
    if sms_pref == "disabled":
        rec = SmsDeliveryLog(
            appointment_id=appointment_id,
            idempotency_key=sms_idem,
            provider="disabled",
            recipient_masked=masked_to,
            status="skipped_disabled",
            error_detail="SMS_PROVIDER=disabled.",
            body_preview=body_text[:180],
        )
        db.add(rec)
        db.commit()
        return {"status": rec.status, "provider": rec.provider, "message_id": None, "detail": rec.error_detail}

    # Safe demo mode guard: never charge or spam real phones from browser demo clicks while DEMO_MODE=true
    if settings.demo_mode and not is_live_telephony:
        rec = SmsDeliveryLog(
            appointment_id=appointment_id,
            idempotency_key=sms_idem,
            provider="demo_guard",
            recipient_masked=masked_to,
            status="skipped_demo",
            error_detail="DEMO_MODE=true on non-PSTN session; skipped external SMS delivery cleanly.",
            body_preview=body_text[:180],
        )
        db.add(rec)
        db.commit()
        return {"status": rec.status, "provider": rec.provider, "message_id": None, "detail": rec.error_detail}

    exotel = ExotelSMSProvider(settings)
    twilio = TwilioSMSProvider(settings)

    candidates: list[SMSProvider] = []
    if sms_pref == "twilio":
        if twilio.is_configured:
            candidates.append(twilio)
        if exotel.is_configured:
            candidates.append(exotel)
    else:
        if exotel.is_configured:
            candidates.append(exotel)
        if twilio.is_configured:
            candidates.append(twilio)

    if not candidates:
        note = (
            "No live SMS provider configured. Set EXOTEL_ENABLED=true + EXOTEL_API_KEY/TOKEN/SID + "
            "EXOTEL_SMS_SENDER_ID (with India DLT Entity/Template IDs), or TWILIO_ENABLED=true fallback."
        )
        rec = SmsDeliveryLog(
            appointment_id=appointment_id,
            idempotency_key=sms_idem,
            provider=sms_pref or "exotel",
            recipient_masked=masked_to,
            status="skipped_unconfigured",
            error_detail=note,
            body_preview=body_text[:180],
        )
        db.add(rec)
        db.commit()
        return {"status": rec.status, "provider": rec.provider, "message_id": None, "detail": note}

    errors: list[str] = []
    for provider in candidates:
        try:
            res = provider.send_sms(to_number=patient_phone, body=body_text, custom_ref=booking_reference)
            rec = SmsDeliveryLog(
                appointment_id=appointment_id,
                idempotency_key=sms_idem,
                provider=provider.provider_name,
                recipient_masked=masked_to,
                provider_message_id=res.get("message_id"),
                status=res.get("status") or "queued",
                error_detail="; ".join(errors) if errors else None,
                body_preview=body_text[:180],
            )
            db.add(rec)
            db.commit()
            logger.info(
                "Confirmation SMS queued via %s (appt_id=%s, to=%s, msg_id=%s)",
                provider.provider_name,
                appointment_id,
                masked_to,
                rec.provider_message_id,
            )
            return {
                "status": rec.status,
                "provider": provider.provider_name,
                "message_id": rec.provider_message_id,
                "detail": f"SMS queued via {provider.provider_name}." + (f" (Fallback after: {errors[0]})" if errors else ""),
            }
        except (SMSProviderError, ValueError) as exc:
            err_str = f"{provider.provider_name}: {exc}"
            errors.append(err_str)
            logger.warning("SMS dispatch error for appt_id=%s (%s)", appointment_id, err_str)

    # All configured providers failed -> persist failure cleanly, never abort committed appointment
    combined_err = " | ".join(errors)
    rec = SmsDeliveryLog(
        appointment_id=appointment_id,
        idempotency_key=sms_idem,
        provider=candidates[0].provider_name,
        recipient_masked=masked_to,
        status="failed",
        error_detail=combined_err[:500],
        body_preview=body_text[:180],
    )
    db.add(rec)
    db.commit()
    return {
        "status": "failed",
        "provider": candidates[0].provider_name,
        "message_id": None,
        "detail": combined_err[:300],
    }


def get_sms_status_summary(db: Session, settings: Settings) -> dict[str, Any]:
    """Return safe SMS configuration + latest delivery summary (no credentials/raw phones)."""
    exotel = ExotelSMSProvider(settings)
    twilio = TwilioSMSProvider(settings)
    latest = db.scalar(select(SmsDeliveryLog).order_by(SmsDeliveryLog.id.desc()).limit(1))
    latest_payload = (
        {
            "id": latest.id,
            "appointment_id": latest.appointment_id,
            "provider": latest.provider,
            "recipient_masked": latest.recipient_masked,
            "provider_message_id": latest.provider_message_id,
            "status": latest.status,
            "error_detail": latest.error_detail,
            "created_at": latest.created_at.isoformat() if latest.created_at else None,
        }
        if latest
        else None
    )
    return {
        "selected_provider": settings.sms_provider,
        "configured": exotel.is_configured or twilio.is_configured,
        "demo_mode_active": settings.demo_mode,
        "exotel_sms": exotel.health_check(),
        "twilio_sms": twilio.health_check(),
        "last_sms": latest_payload,
    }
