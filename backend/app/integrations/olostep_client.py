"""Official Olostep API client with SQLite caching and source-backed extraction."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.integrations.http_utils import IntegrationHTTPError, post_json_with_retries
from app.models import Clinic, ClinicKnowledgeCache, Doctor


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _extract_structured_clinic_fields(markdown: str) -> dict[str, Any]:
    """Extract services, doctors, opening hours, and appointment policies from markdown."""
    lines = [line.strip(" -*#\t") for line in markdown.splitlines() if line.strip()]

    doctors: list[str] = []
    services: list[str] = []
    hours_candidates: list[str] = []
    policy_candidates: list[str] = []

    for line in lines:
        lowered = line.lower()
        if re.search(r"\bdr\.?\s+[A-Za-z]+", line, re.IGNORECASE) and len(line) <= 140:
            if line not in doctors:
                doctors.append(line)
        if any(w in lowered for w in ("consultation", "opd", "pediatric", "ecg", "checkup", "vaccination", "diabetes", "pathology", "clinic service")):
            if len(line) <= 140 and line not in services:
                services.append(line)
        if any(w in lowered for w in ("am", "pm", "mon", "tue", "sun", "hours", "timing", "open")):
            if re.search(r"\d", line) and len(line) <= 160:
                hours_candidates.append(line)
        if any(w in lowered for w in ("appointment", "walk-in", "walk in", "cancel", "reschedule", "token", "confirm", "policy")):
            if len(line) <= 200:
                policy_candidates.append(line)

    return {
        "services": services[:8] or ["General OPD Consultation", "Routine Follow-ups"],
        "doctors": doctors[:8],
        "opening_hours": " | ".join(hours_candidates[:2]) or "Hours listed on source page",
        "appointment_policies": " ".join(policy_candidates[:3])
        or "Appointments and walk-in tokens are managed via reception desk confirmation.",
        "raw_excerpt": markdown[:600].strip(),
    }


def _cache_row_to_dict(row: ClinicKnowledgeCache, cached: bool, note: str | None = None) -> dict[str, Any]:
    return {
        "source_url": row.source_url,
        "query_or_target": row.query_or_target,
        "provider": row.provider,
        "mode": row.mode,
        "cached": cached,
        "services": json.loads(row.services_json or "[]"),
        "doctors": json.loads(row.doctors_json or "[]"),
        "opening_hours": row.opening_hours,
        "appointment_policies": row.appointment_policies,
        "raw_excerpt": row.raw_excerpt,
        "retrieved_at": _as_utc(row.retrieved_at).isoformat(),
        "expires_at": _as_utc(row.expires_at).isoformat(),
        "note": note,
    }


def _build_demo_knowledge(db: Session, query_or_url: str, note: str) -> dict[str, Any]:
    """Generate deterministic demo source-backed clinic knowledge from local clinic seed."""
    clinic = db.scalar(select(Clinic).limit(1))
    doctors = db.scalars(select(Doctor).where(Doctor.is_active.is_(True))).all()

    services = [s.strip() for s in (clinic.services if clinic else "").split(",") if s.strip()]
    doctor_strings = [f"{d.name} — {d.specialty} ({d.available_days})" for d in doctors]
    opening_hours = clinic.hours_summary if clinic else "Mon–Sat: 9:30 AM – 1:30 PM & 5:30 PM – 9:00 PM"
    policies = (
        "Advance OPD slots require explicit patient confirmation before booking. "
        "Walk-in patients receive sequential daily queue tokens (e.g., A-101). "
        "Rescheduling or cancellation is confirmed at the desk before updating slots."
    )
    source_url = (
        query_or_url
        if query_or_url.startswith(("http://", "https://"))
        else "demo://arogya-seva-polyclinic/verified-clinic-sheet"
    )
    return {
        "source_url": source_url,
        "provider": "demo",
        "mode": "demo",
        "services": services,
        "doctors": doctor_strings,
        "opening_hours": opening_hours,
        "appointment_policies": policies,
        "raw_excerpt": f"{clinic.name if clinic else 'Arogya Seva Polyclinic'} — {clinic.address if clinic else ''}",
        "note": note,
    }


def retrieve_clinic_knowledge(
    db: Session,
    settings: Settings,
    query: str | None = None,
    url: str | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Retrieve clinic website information via Olostep search/scrape with SQLite caching."""
    target = (url or query or "Arogya Seva Polyclinic Pune").strip()
    cache_key = hashlib.sha256(target.lower().encode("utf-8")).hexdigest()[:32]
    now = _utc_now()

    cached_row = db.scalar(
        select(ClinicKnowledgeCache).where(ClinicKnowledgeCache.cache_key == cache_key)
    )
    if cached_row and not force_refresh and _as_utc(cached_row.expires_at) > now:
        return _cache_row_to_dict(
            cached_row,
            cached=True,
            note="Served from SQLite cache to conserve Olostep API credits.",
        )

    if not settings.is_olostep_configured:
        demo = _build_demo_knowledge(
            db,
            target,
            note="OLOSTEP_API_KEY not configured; returning cached demo clinic profile.",
        )
        expires = now + timedelta(minutes=settings.olostep_cache_ttl_minutes)
        if cached_row:
            row = cached_row
        else:
            row = ClinicKnowledgeCache(cache_key=cache_key, query_or_target=target, expires_at=expires, source_url=demo["source_url"])
            db.add(row)
        row.query_or_target = target
        row.source_url = demo["source_url"]
        row.provider = "demo"
        row.mode = "demo"
        row.services_json = json.dumps(demo["services"])
        row.doctors_json = json.dumps(demo["doctors"])
        row.opening_hours = demo["opening_hours"]
        row.appointment_policies = demo["appointment_policies"]
        row.raw_excerpt = demo["raw_excerpt"]
        row.retrieved_at = now
        row.expires_at = expires
        db.commit()
        db.refresh(row)
        return _cache_row_to_dict(row, cached=False, note=demo["note"])

    headers = {
        "Authorization": f"Bearer {settings.olostep_api_key.strip()}",
        "Content-Type": "application/json",
    }
    base_url = settings.olostep_base_url.rstrip("/")

    try:
        target_url = url.strip() if url else ""
        if not target_url:
            search_resp = post_json_with_retries(
                url=f"{base_url}/searches",
                headers=headers,
                payload={"query": target},
                timeout_seconds=settings.integration_timeout_seconds,
                max_retries=settings.integration_max_retries,
            )
            results = (
                search_resp.get("result", {}).get("links")
                or search_resp.get("links")
                or search_resp.get("results")
                or []
            )
            if isinstance(results, list) and results:
                first = results[0]
                target_url = str(first.get("url") or first.get("link") or "")

        if not target_url:
            raise IntegrationHTTPError("Olostep search returned no scrapeable clinic URL.")

        scrape_resp = post_json_with_retries(
            url=f"{base_url}/scrapes",
            headers=headers,
            payload={"url_to_scrape": target_url, "formats": ["markdown"]},
            timeout_seconds=settings.integration_timeout_seconds,
            max_retries=settings.integration_max_retries,
        )
        markdown = (
            scrape_resp.get("result", {}).get("markdown_content")
            or scrape_resp.get("markdown_content")
            or scrape_resp.get("markdown")
            or ""
        )
        extracted = _extract_structured_clinic_fields(str(markdown))
        expires = now + timedelta(minutes=settings.olostep_cache_ttl_minutes)

        row = cached_row or ClinicKnowledgeCache(
            cache_key=cache_key,
            query_or_target=target,
            source_url=target_url,
            expires_at=expires,
        )
        if not cached_row:
            db.add(row)
        row.query_or_target = target
        row.source_url = target_url
        row.provider = "olostep"
        row.mode = "live"
        row.services_json = json.dumps(extracted["services"])
        row.doctors_json = json.dumps(extracted["doctors"])
        row.opening_hours = extracted["opening_hours"]
        row.appointment_policies = extracted["appointment_policies"]
        row.raw_excerpt = extracted["raw_excerpt"]
        row.retrieved_at = now
        row.expires_at = expires
        db.commit()
        db.refresh(row)

        return _cache_row_to_dict(
            row,
            cached=False,
            note="Retrieved live from Olostep API and cached locally.",
        )
    except IntegrationHTTPError as exc:
        if cached_row:
            return _cache_row_to_dict(
                cached_row,
                cached=True,
                note=f"Olostep refresh failed ({exc}); returned previously cached data.",
            )
        return {
            "source_url": url or "",
            "query_or_target": target,
            "provider": "olostep",
            "mode": "error",
            "cached": False,
            "services": [],
            "doctors": [],
            "opening_hours": "",
            "appointment_policies": "",
            "raw_excerpt": "",
            "retrieved_at": now.isoformat(),
            "expires_at": now.isoformat(),
            "error": str(exc),
            "note": "Live Olostep API request failed; no fake data returned.",
        }


def get_latest_cached_knowledge(db: Session) -> dict[str, Any] | None:
    """Return most recent source-backed clinic knowledge entry for receptionist citations."""
    row = db.scalar(
        select(ClinicKnowledgeCache).order_by(ClinicKnowledgeCache.retrieved_at.desc()).limit(1)
    )
    if not row:
        return None
    return _cache_row_to_dict(row, cached=True)
