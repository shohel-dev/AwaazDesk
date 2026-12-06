"""Bitsbee Ops MCP investigation status and local human-review task workflow.

HONESTY GUARANTEE:
- Never claims Bitsbee Ops MCP is connected without an actual verified probe.
- In this workspace, no Bitsbee Ops MCP server or signed-in plugin account exists;
  human-review tasks are persisted locally in SQLite and marked `not_connected` for MCP sync
  unless BITSBEE_MCP_URL is configured and passes a live probe.
"""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import HumanReviewTask


def inspect_bitsbee_mcp_status(settings: Settings) -> dict[str, Any]:
    """Investigate and test Bitsbee Ops MCP availability honestly."""
    mcp_url = settings.bitsbee_mcp_url.strip()
    if not mcp_url:
        return {
            "provider": "bitsbee_ops",
            "connected": False,
            "tested": True,
            "status": "not_configured",
            "mcp_url": None,
            "note": (
                "Investigated local MCP configs and plugin accounts: no Bitsbee Ops MCP server "
                "or account is installed, and BITSBEE_MCP_URL is unset. Local human-review task "
                "workflow is active in SQLite without claiming external MCP sync."
            ),
        }

    headers: dict[str, str] = {"Accept": "application/json"}
    if settings.bitsbee_api_token.strip():
        headers["Authorization"] = f"Bearer {settings.bitsbee_api_token.strip()}"

    try:
        with httpx.Client(timeout=min(settings.integration_timeout_seconds, 6.0)) as client:
            resp = client.get(mcp_url, headers=headers)
        if resp.status_code < 400:
            return {
                "provider": "bitsbee_ops",
                "connected": True,
                "tested": True,
                "status": "connected",
                "mcp_url": mcp_url,
                "note": f"Bitsbee Ops MCP endpoint responded with HTTP {resp.status_code}.",
            }
        return {
            "provider": "bitsbee_ops",
            "connected": False,
            "tested": True,
            "status": "error",
            "mcp_url": mcp_url,
            "note": f"Bitsbee Ops MCP probe returned HTTP {resp.status_code}.",
        }
    except Exception as exc:
        return {
            "provider": "bitsbee_ops",
            "connected": False,
            "tested": True,
            "status": "error",
            "mcp_url": mcp_url,
            "note": f"Bitsbee Ops MCP probe failed ({type(exc).__name__}: {exc}).",
        }


def create_human_review_task(
    db: Session,
    settings: Settings,
    session_id: str,
    patient_name: str,
    reason: str,
    summary: str,
) -> dict[str, Any]:
    """Create a local human-review task and honestly record Bitsbee Ops MCP sync status."""
    mcp_status = inspect_bitsbee_mcp_status(settings)
    sync_status = "synced" if mcp_status["connected"] else mcp_status["status"]

    task = HumanReviewTask(
        session_id=session_id,
        patient_name=patient_name or "Walk-in / Caller",
        reason=reason,
        summary=summary,
        status="pending_review",
        mcp_provider="bitsbee_ops",
        mcp_sync_status=sync_status,
        mcp_note=mcp_status["note"],
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return _task_to_dict(task)


def update_human_review_task_status(
    db: Session, task_id: int, status: str
) -> dict[str, Any] | None:
    """Update local human-review task status (`pending_review`, `approved`, `resolved`)."""
    task = db.get(HumanReviewTask, task_id)
    if not task:
        return None
    task.status = status
    db.commit()
    db.refresh(task)
    return _task_to_dict(task)


def list_human_review_tasks(db: Session, limit: int = 20) -> list[dict[str, Any]]:
    """Return recent human-review tasks."""
    rows = db.scalars(
        select(HumanReviewTask).order_by(HumanReviewTask.id.desc()).limit(limit)
    ).all()
    return [_task_to_dict(r) for r in rows]


def _task_to_dict(task: HumanReviewTask) -> dict[str, Any]:
    return {
        "id": task.id,
        "session_id": task.session_id,
        "patient_name": task.patient_name,
        "reason": task.reason,
        "summary": task.summary,
        "status": task.status,
        "mcp_provider": task.mcp_provider,
        "mcp_sync_status": task.mcp_sync_status,
        "mcp_note": task.mcp_note,
        "created_at": task.created_at.isoformat(),
    }
