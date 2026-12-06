"""SQLite database engine, session management, and constraint migrations."""

from collections.abc import Generator
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Base declarative class for SQLAlchemy ORM models."""


settings = get_settings()

connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}

engine = create_engine(
    settings.database_url,
    connect_args=connect_args,
    future=True,
)

SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _deduplicate_legacy_queue_tokens(conn) -> None:
    """Safely remove legacy duplicate queue_tokens before enforcing unique indexes."""
    # 1. Deduplicate tokens pointing to the same non-null appointment_id
    dup_appts = conn.execute(
        text(
            "SELECT appointment_id FROM queue_tokens "
            "WHERE appointment_id IS NOT NULL "
            "GROUP BY appointment_id HAVING COUNT(*) > 1"
        )
    ).fetchall()
    for (appt_id,) in dup_appts:
        rows = conn.execute(
            text(
                "SELECT id, token_number FROM queue_tokens "
                "WHERE appointment_id = :aid "
                "ORDER BY CASE status "
                "WHEN 'in_consultation' THEN 0 "
                "WHEN 'waiting' THEN 1 "
                "WHEN 'completed' THEN 2 "
                "ELSE 3 END, id ASC"
            ),
            {"aid": appt_id},
        ).fetchall()
        keep_id, keep_num = rows[0]
        extra_ids = [r[0] for r in rows[1:]]
        for eid in extra_ids:
            conn.execute(text("DELETE FROM queue_tokens WHERE id = :tid"), {"tid": eid})
        conn.execute(
            text(
                "INSERT INTO appointment_audit_logs "
                "(appointment_id, action, actor, token_number, details, created_at) "
                "VALUES (:aid, 'legacy_duplicate_tokens_deduped', 'migration', :tnum, :details, CURRENT_TIMESTAMP)"
            ),
            {
                "aid": appt_id,
                "tnum": keep_num,
                "details": f"Removed {len(extra_ids)} legacy duplicate token row(s); kept token id={keep_id}.",
            },
        )

    # 2. Deduplicate any (clinic_id, token_date, token_number) collisions
    dup_daily = conn.execute(
        text(
            "SELECT clinic_id, token_date, token_number FROM queue_tokens "
            "GROUP BY clinic_id, token_date, token_number HAVING COUNT(*) > 1"
        )
    ).fetchall()
    for clinic_id, token_date, token_number in dup_daily:
        rows = conn.execute(
            text(
                "SELECT id FROM queue_tokens "
                "WHERE clinic_id = :cid AND token_date = :tdate AND token_number = :tnum "
                "ORDER BY id ASC"
            ),
            {"cid": clinic_id, "tdate": token_date, "tnum": token_number},
        ).fetchall()
        for (eid,) in rows[1:]:
            conn.execute(text("DELETE FROM queue_tokens WHERE id = :tid"), {"tid": eid})


def ensure_schema_constraints() -> None:
    """Create tables and migrate/enforce SQLite unique constraints on existing DB files."""
    Base.metadata.create_all(bind=engine)
    if engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            # Add idempotency_key column if upgrading an older SQLite database
            cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(appointments)")).fetchall()
            }
            if "idempotency_key" not in cols:
                conn.execute(
                    text("ALTER TABLE appointments ADD COLUMN idempotency_key VARCHAR(80)")
                )
            _deduplicate_legacy_queue_tokens(conn)
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_appointments_idempotency_key "
                    "ON appointments (idempotency_key) WHERE idempotency_key IS NOT NULL"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_unique_active_doctor_slot "
                    "ON appointments (doctor_id, appointment_date, time_slot) "
                    "WHERE status IN ('confirmed', 'pending_confirmation')"
                )
            )
            # Upgrade ix_unique_daily_queue_token to include clinic_id
            conn.execute(text("DROP INDEX IF EXISTS ix_unique_daily_queue_token"))
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_unique_daily_queue_token "
                    "ON queue_tokens (clinic_id, token_date, token_number)"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_unique_token_per_appointment "
                    "ON queue_tokens (appointment_id) WHERE appointment_id IS NOT NULL"
                )
            )
