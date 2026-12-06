"""Official Crustdata API client for B2B healthcare business discovery.

STRICT PRIVACY BOUNDARY:
- Kept completely separate from patient records.
- Never exposes private/personal contact details (personal emails, mobile numbers).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.integrations.http_utils import IntegrationHTTPError, post_json_with_retries
from app.models import ClinicDiscoveryCache

DEMO_HEALTHCARE_BUSINESSES: list[dict[str, Any]] = [
    {
        "company_name": "Sahyadri Neighborhood Clinics Pvt Ltd",
        "domain": "sahyadriclinics-demo.example",
        "website": "https://sahyadriclinics-demo.example",
        "city": "Pune",
        "country": "India",
        "industry": "Medical Practices & Outpatient Clinics",
        "employee_count_range": "11-50",
        "specialties": ["General Medicine", "Pediatrics", "Preventive Diagnostics"],
        "description": "Synthetic demo healthcare network operating multi-specialty neighborhood OPD clinics.",
    },
    {
        "company_name": "Deccan Care Polyclinic & Diagnostics",
        "domain": "deccancare-demo.example",
        "website": "https://deccancare-demo.example",
        "city": "Pune",
        "country": "India",
        "industry": "Outpatient Care Centers",
        "employee_count_range": "11-50",
        "specialties": ["Diabetology", "Family Medicine", "ECG & Blood Collection"],
        "description": "Synthetic demo community clinic focused on chronic care and walk-in consultations.",
    },
    {
        "company_name": "Prana Health Point Mumbai",
        "domain": "pranahealth-demo.example",
        "website": "https://pranahealth-demo.example",
        "city": "Mumbai",
        "country": "India",
        "industry": "Healthcare Services",
        "employee_count_range": "51-200",
        "specialties": ["Primary Care", "Women & Child Health", "Vaccination"],
        "description": "Synthetic demo urban clinic chain serving multilingual patients.",
    },
]


def _sanitize_company(raw: dict[str, Any]) -> dict[str, Any]:
    """Strip private/personal contact fields and keep only public business metadata."""
    domain = str(
        raw.get("company_website_domain")
        or raw.get("domain")
        or raw.get("website")
        or ""
    ).strip()
    website = str(raw.get("company_website") or raw.get("website") or "").strip()
    if domain and not website:
        website = f"https://{domain}"

    headcount = (
        raw.get("employee_count_range")
        or raw.get("headcount_range")
        or raw.get("headcount")
        or "Unknown"
    )
    specialties = raw.get("specialties") or raw.get("categories") or []
    if isinstance(specialties, str):
        specialties = [s.strip() for s in specialties.split(",") if s.strip()]

    return {
        "company_name": str(
            raw.get("company_name") or raw.get("name") or "Healthcare Organization"
        ),
        "domain": domain,
        "website": website,
        "city": str(raw.get("city") or raw.get("hq_city") or raw.get("location") or ""),
        "country": str(raw.get("country") or raw.get("hq_country") or "India"),
        "industry": str(raw.get("industry") or "Healthcare"),
        "employee_count_range": str(headcount),
        "specialties": list(specialties)[:6] if isinstance(specialties, list) else [],
        "description": str(raw.get("description") or raw.get("company_description") or "")[:280],
    }


def discover_healthcare_businesses(
    db: Session,
    settings: Settings,
    query: str,
    domain: str | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Search and optionally enrich healthcare businesses via Crustdata API (or demo mode)."""
    cleaned_query = (query or "clinics in Pune India").strip()
    cleaned_domain = (domain or "").strip()
    cache_key = hashlib.sha256(
        f"{cleaned_query.lower()}|{cleaned_domain.lower()}|{limit}".encode("utf-8")
    ).hexdigest()[:32]
    now = datetime.now(timezone.utc)

    if not settings.is_crustdata_configured:
        filtered = [
            _sanitize_company(c)
            for c in DEMO_HEALTHCARE_BUSINESSES
            if not cleaned_query
            or any(
                token in json.dumps(c).lower()
                for token in cleaned_query.lower().split()
            )
        ] or [_sanitize_company(c) for c in DEMO_HEALTHCARE_BUSINESSES]

        if cleaned_domain:
            filtered = [
                {
                    **_sanitize_company(DEMO_HEALTHCARE_BUSINESSES[0]),
                    "company_name": f"Demo Clinic ({cleaned_domain})",
                    "domain": cleaned_domain,
                    "website": f"https://{cleaned_domain}",
                }
            ]

        results = filtered[:limit]
        row = db.scalar(
            select(ClinicDiscoveryCache).where(ClinicDiscoveryCache.cache_key == cache_key)
        )
        if not row:
            row = ClinicDiscoveryCache(
                cache_key=cache_key,
                provider="demo",
                mode="demo",
                results_json=json.dumps(results),
                retrieved_at=now,
            )
            db.add(row)
        else:
            row.results_json = json.dumps(results)
            row.retrieved_at = now
        db.commit()

        return {
            "query": cleaned_query,
            "domain": cleaned_domain or None,
            "provider": "demo",
            "mode": "demo",
            "isolated_from_patients": True,
            "private_contacts_redacted": True,
            "retrieved_at": now.isoformat(),
            "results": results,
            "note": "CRUSTDATA_API_KEY not configured; returning synthetic demo healthcare companies.",
        }

    headers = {
        "Authorization": f"Bearer {settings.crustdata_api_key.strip()}",
        "x-api-version": settings.crustdata_api_version,
        "Content-Type": "application/json",
    }
    base_url = settings.crustdata_base_url.rstrip("/")

    try:
        raw_items: list[dict[str, Any]] = []
        if cleaned_domain:
            enrich_resp = post_json_with_retries(
                url=f"{base_url}/company/enrich",
                headers=headers,
                payload={"domains": [cleaned_domain]},
                timeout_seconds=settings.integration_timeout_seconds,
                max_retries=settings.integration_max_retries,
            )
            candidates = (
                enrich_resp.get("companies")
                or enrich_resp.get("data")
                or enrich_resp.get("results")
                or []
            )
            if isinstance(candidates, list):
                raw_items.extend(c for c in candidates if isinstance(c, dict))
        else:
            search_resp = post_json_with_retries(
                url=f"{base_url}/company/search",
                headers=headers,
                payload={"search": {"query": cleaned_query}, "limit": limit},
                timeout_seconds=settings.integration_timeout_seconds,
                max_retries=settings.integration_max_retries,
            )
            candidates = (
                search_resp.get("companies")
                or search_resp.get("data")
                or search_resp.get("results")
                or []
            )
            if isinstance(candidates, list):
                raw_items.extend(c for c in candidates if isinstance(c, dict))

        sanitized = [_sanitize_company(item) for item in raw_items[:limit]]
        row = db.scalar(
            select(ClinicDiscoveryCache).where(ClinicDiscoveryCache.cache_key == cache_key)
        )
        if not row:
            row = ClinicDiscoveryCache(
                cache_key=cache_key,
                provider="crustdata",
                mode="live",
                results_json=json.dumps(sanitized),
                retrieved_at=now,
            )
            db.add(row)
        else:
            row.provider = "crustdata"
            row.mode = "live"
            row.results_json = json.dumps(sanitized)
            row.retrieved_at = now
        db.commit()

        return {
            "query": cleaned_query,
            "domain": cleaned_domain or None,
            "provider": "crustdata",
            "mode": "live",
            "isolated_from_patients": True,
            "private_contacts_redacted": True,
            "retrieved_at": now.isoformat(),
            "results": sanitized,
            "note": "Live Crustdata B2B company discovery (public business attributes only).",
        }
    except IntegrationHTTPError as exc:
        return {
            "query": cleaned_query,
            "domain": cleaned_domain or None,
            "provider": "crustdata",
            "mode": "error",
            "isolated_from_patients": True,
            "private_contacts_redacted": True,
            "retrieved_at": now.isoformat(),
            "results": [],
            "error": str(exc),
            "note": "Live Crustdata API request failed; no fake company data returned.",
        }
