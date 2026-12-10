from collections.abc import Generator
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Base declarative class for all ORM models."""


def normalize_database_url(url: str) -> str:
    """Rewrite cloud postgres:// / postgresql:// URLs to use the installed psycopg v3 driver."""
    trimmed = url.strip()
    if trimmed.startswith("postgres://"):
        return "postgresql+psycopg://" + trimmed[len("postgres://") :]
    if trimmed.startswith("postgresql://"):
        return "postgresql+psycopg://" + trimmed[len("postgresql://") :]
    return trimmed


def build_engine(database_url: str | None = None):
    """Create a SQLAlchemy engine for PostgreSQL (or SQLite in tests)."""
    url = normalize_database_url(database_url or get_settings().database_url)
    if url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
    else:
        connect_args = {"connect_timeout": 10}
    return create_engine(url, pool_pre_ping=True, connect_args=connect_args)


engine = build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db(target_engine=None) -> None:
    """Create all tables and apply safe additive column migrations if needed."""
    import app.db.models  # noqa: F401

    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    if eng.dialect.name == "postgresql":
        _ensure_postgres_columns(eng)


def _ensure_postgres_columns(eng) -> None:
    statements = [
        "ALTER TABLE registers ADD COLUMN IF NOT EXISTS range_raw TEXT",
        "ALTER TABLE registers ADD COLUMN IF NOT EXISTS non_volatile BOOLEAN",
        "ALTER TABLE registers ADD COLUMN IF NOT EXISTS reference_register INTEGER",
        "ALTER TABLE registers ADD COLUMN IF NOT EXISTS bit_position INTEGER",
        "ALTER TABLE registers ALTER COLUMN name TYPE TEXT",
        "ALTER TABLE registers ALTER COLUMN chapter TYPE TEXT",
        "ALTER TABLE registers ALTER COLUMN default_value TYPE TEXT",
        "ALTER TABLE registers ALTER COLUMN unit TYPE TEXT",
        "ALTER TABLE registers ALTER COLUMN scale_factor TYPE TEXT",
        "ALTER TABLE registers ALTER COLUMN range_min TYPE TEXT",
        "ALTER TABLE registers ALTER COLUMN range_max TYPE TEXT",
        "ALTER TABLE registers ALTER COLUMN data_type TYPE VARCHAR(64)",
        "ALTER TABLE registers ALTER COLUMN register_type TYPE VARCHAR(64)",
        "ALTER TABLE registers ALTER COLUMN function_code TYPE VARCHAR(64)",
        "ALTER TABLE registers ALTER COLUMN access_mode TYPE VARCHAR(32)",
        "ALTER TABLE registers ALTER COLUMN category TYPE VARCHAR(64)",
        "ALTER TABLE modbus_commands ALTER COLUMN command_tag TYPE TEXT",
        "ALTER TABLE modbus_commands ALTER COLUMN command_name TYPE TEXT",
        "ALTER TABLE modbus_commands ALTER COLUMN subsystem TYPE TEXT",
        "ALTER TABLE registers ADD COLUMN IF NOT EXISTS extra_fields JSONB",
        "ALTER TABLE modbus_commands ADD COLUMN IF NOT EXISTS extra_fields JSONB",
        "ALTER TABLE product_commands DROP COLUMN IF EXISTS review_status",
    ]
    with eng.begin() as conn:
        legacy_exists = conn.execute(text("SELECT to_regclass('public.product_registers')")).scalar()
        if legacy_exists is not None:
            conn.execute(text("DROP TABLE IF EXISTS product_registers CASCADE"))
            conn.execute(
                text(
                    "TRUNCATE TABLE product_commands, range_reference_data, registers, modbus_commands, "
                    "products, product_ranges, vendors, ingestion_jobs RESTART IDENTITY CASCADE"
                )
            )
        for stmt in statements:
            conn.execute(text(stmt))


def get_db() -> Generator[Session, None, None]:
    """Yield a transactional database session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
