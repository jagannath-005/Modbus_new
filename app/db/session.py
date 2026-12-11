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
        "ALTER TABLE registers ADD COLUMN IF NOT EXISTS display_name TEXT",
        "ALTER TABLE registers ADD COLUMN IF NOT EXISTS protocol_address INTEGER",
        "ALTER TABLE registers ALTER COLUMN register_type TYPE VARCHAR(64)",
        "ALTER TABLE registers ALTER COLUMN function_code TYPE VARCHAR(64)",
        "ALTER TABLE registers ALTER COLUMN data_type TYPE VARCHAR(64)",
        "ALTER TABLE registers ALTER COLUMN access_mode TYPE VARCHAR(32)",
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='registers' AND column_name='name') THEN EXECUTE 'UPDATE registers SET display_name = COALESCE(display_name, name, ''Register'')'; END IF; END $$;",
        "ALTER TABLE registers ALTER COLUMN display_name SET NOT NULL",
        "DROP INDEX IF EXISTS ix_registers_category",
        "ALTER TABLE registers DROP COLUMN IF EXISTS address_end",
        "ALTER TABLE registers DROP COLUMN IF EXISTS name",
        "ALTER TABLE registers DROP COLUMN IF EXISTS description",
        "ALTER TABLE registers DROP COLUMN IF EXISTS scale_factor",
        "ALTER TABLE registers DROP COLUMN IF EXISTS unit",
        "ALTER TABLE registers DROP COLUMN IF EXISTS chapter",
        "ALTER TABLE registers DROP COLUMN IF EXISTS category",
        "ALTER TABLE registers DROP COLUMN IF EXISTS default_value",
        "ALTER TABLE registers DROP COLUMN IF EXISTS range_min",
        "ALTER TABLE registers DROP COLUMN IF EXISTS range_max",
        "ALTER TABLE registers DROP COLUMN IF EXISTS range_raw",
        "ALTER TABLE registers DROP COLUMN IF EXISTS non_volatile",
        "ALTER TABLE registers DROP COLUMN IF EXISTS reference_register",
        "ALTER TABLE registers DROP COLUMN IF EXISTS bit_position",
        "ALTER TABLE registers DROP COLUMN IF EXISTS enum_or_bitmask",
        "ALTER TABLE registers DROP COLUMN IF EXISTS extra_fields",
        "ALTER TABLE registers DROP COLUMN IF EXISTS enrichment_metadata",
        "ALTER TABLE modbus_commands ALTER COLUMN command_tag TYPE TEXT",
        "ALTER TABLE modbus_commands ALTER COLUMN command_name TYPE TEXT",
        "ALTER TABLE modbus_commands ALTER COLUMN subsystem TYPE TEXT",
        "ALTER TABLE modbus_commands ADD COLUMN IF NOT EXISTS display_name TEXT",
        "ALTER TABLE modbus_commands ADD COLUMN IF NOT EXISTS register_type VARCHAR(64)",
        "ALTER TABLE modbus_commands ADD COLUMN IF NOT EXISTS function_code VARCHAR(64)",
        "ALTER TABLE modbus_commands ADD COLUMN IF NOT EXISTS protocol_address INTEGER",
        "ALTER TABLE modbus_commands ADD COLUMN IF NOT EXISTS register_address INTEGER",
        "ALTER TABLE modbus_commands ADD COLUMN IF NOT EXISTS no_of_registers INTEGER",
        "ALTER TABLE modbus_commands ADD COLUMN IF NOT EXISTS data_type VARCHAR(64)",
        "ALTER TABLE modbus_commands ADD COLUMN IF NOT EXISTS access_mode VARCHAR(32)",
        "ALTER TABLE modbus_commands ADD COLUMN IF NOT EXISTS description TEXT",
        "ALTER TABLE modbus_commands DROP COLUMN IF EXISTS extra_fields",
        "ALTER TABLE modbus_commands DROP COLUMN IF EXISTS enrichment_metadata",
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
