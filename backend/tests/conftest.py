"""Pytest session configuration using an isolated temporary SQLite database."""

import os
import tempfile
import uuid
from pathlib import Path

_TEST_DB = Path(tempfile.gettempdir()) / f"awaazdesk_test_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB.as_posix()}"
# Keep automated test runs isolated from local live .env provider keys/trial credits
os.environ["DEMO_MODE"] = "true"
os.environ["LLM_PROVIDER"] = "demo"
os.environ["ASR_PROVIDER"] = "browser"
os.environ["TTS_PROVIDER"] = "browser"
os.environ["TELEPHONY_PROVIDER"] = "local_simulator"
os.environ["EXOTEL_ENABLED"] = "false"
os.environ["TWILIO_ENABLED"] = "false"
os.environ["SMS_PROVIDER"] = "exotel"
os.environ["PUBLIC_BASE_URL"] = ""
os.environ["PUBLIC_WSS_URL"] = ""

import pytest  # noqa: E402

from app.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.database import SessionLocal, engine, ensure_schema_constraints  # noqa: E402
from app.seed import seed_demo_data  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def isolated_test_database():
    """Initialize isolated schema, constraints, and synthetic seed data for tests."""
    ensure_schema_constraints()
    db = SessionLocal()
    try:
        seed_demo_data(db)
    finally:
        db.close()

    yield

    engine.dispose()
    if _TEST_DB.exists():
        _TEST_DB.unlink(missing_ok=True)
