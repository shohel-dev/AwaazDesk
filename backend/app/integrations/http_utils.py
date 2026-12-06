"""Shared HTTP retry, timeout, and error-handling utilities for sponsor APIs."""

from __future__ import annotations

import time
from typing import Any

import httpx


class IntegrationHTTPError(RuntimeError):
    """Raised when an external integration HTTP call fails after retries."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def post_json_with_retries(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float = 12.0,
    max_retries: int = 2,
) -> dict[str, Any]:
    """Execute a POST JSON request with timeout handling and bounded retries."""
    last_error: Exception | None = None
    attempts = max(1, max_retries + 1)

    for attempt in range(attempts):
        try:
            with httpx.Client(timeout=timeout_seconds) as client:
                response = client.post(url, headers=headers, json=payload)

            if response.status_code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                time.sleep(0.5 * (2**attempt))
                continue

            if response.status_code >= 400:
                snippet = response.text[:250].strip()
                raise IntegrationHTTPError(
                    f"HTTP {response.status_code} from {url}: {snippet}",
                    status_code=response.status_code,
                )

            data = response.json()
            if not isinstance(data, dict):
                raise IntegrationHTTPError(f"Unexpected non-object JSON from {url}")
            return data
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = exc
            if attempt < attempts - 1:
                time.sleep(0.5 * (2**attempt))
                continue
            raise IntegrationHTTPError(
                f"Network/timeout error calling {url}: {type(exc).__name__}: {exc}"
            ) from exc

    raise IntegrationHTTPError(f"Request to {url} failed: {last_error}")
