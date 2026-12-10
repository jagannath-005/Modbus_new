from datetime import datetime, timezone
import uuid

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base

JSONVariant = JSON().with_variant(JSONB(), "postgresql")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Vendor(Base):
    """Equipment manufacturer / vendor (e.g. Schneider Electric)."""

    __tablename__ = "vendors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    ranges: Mapped[list["ProductRange"]] = relationship(
        back_populates="vendor", cascade="all, delete-orphan"
    )


class ProductRange(Base):
    """Product family or range under a vendor (e.g. PM5xxx, PM7000, EM6400)."""

    __tablename__ = "product_ranges"
    __table_args__ = (UniqueConstraint("vendor_id", "name", name="uq_vendor_range"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vendor_id: Mapped[int] = mapped_column(
        ForeignKey("vendors.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    vendor: Mapped["Vendor"] = relationship(back_populates="ranges")
    products: Mapped[list["Product"]] = relationship(
        back_populates="product_range", cascade="all, delete-orphan"
    )
    reference_data: Mapped[list["RangeReferenceData"]] = relationship(
        back_populates="product_range", cascade="all, delete-orphan"
    )


class Product(Base):
    """Specific device model within a range (e.g. PM5650, PM5560, EM6400_Base)."""

    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("range_id", "model_name", name="uq_range_model"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    range_id: Mapped[int] = mapped_column(
        ForeignKey("product_ranges.id", ondelete="CASCADE"), nullable=False, index=True
    )
    model_name: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    product_range: Mapped["ProductRange"] = relationship(back_populates="products")
    accepted_registers: Mapped[list["AcceptedRegister"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )
    rejected_registers: Mapped[list["RejectedRegister"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )
    product_commands: Mapped[list["ProductCommand"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )


class IngestionJob(Base):
    """Tracks staged preview extractions and committed ingestion batches."""

    __tablename__ = "ingestion_jobs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    status: Mapped[str] = mapped_column(String(32), default="staged", nullable=False, index=True)
    vendor_name: Mapped[str] = mapped_column(String(120), nullable=False)
    range_name: Mapped[str] = mapped_column(String(120), nullable=False)
    requested_models: Mapped[list[str]] = mapped_column(JSONVariant, default=list, nullable=False)
    source_files: Mapped[list[dict]] = mapped_column(JSONVariant, default=list, nullable=False)
    staged_payload: Mapped[dict] = mapped_column(JSONVariant, default=dict, nullable=False)
    summary: Mapped[dict] = mapped_column(JSONVariant, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    accepted_registers: Mapped[list["AcceptedRegister"]] = relationship(back_populates="job")
    rejected_registers: Mapped[list["RejectedRegister"]] = relationship(back_populates="job")
    product_commands: Mapped[list["ProductCommand"]] = relationship(back_populates="job")


class Register(Base):
    """Canonical normalized Modbus register or coil definition."""

    __tablename__ = "registers"
    __table_args__ = (
        Index("ix_registers_addr_type", "address", "register_type"),
        Index("ix_registers_category", "category"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    address: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    address_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    register_type: Mapped[str] = mapped_column(String(64), default="holding", nullable=False)
    function_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    data_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    size_words: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scale_factor: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit: Mapped[str | None] = mapped_column(Text, nullable=True)
    access_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    chapter: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str] = mapped_column(String(64), default="measurement", nullable=False)
    default_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    range_min: Mapped[str | None] = mapped_column(Text, nullable=True)
    range_max: Mapped[str | None] = mapped_column(Text, nullable=True)
    range_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    non_volatile: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reference_register: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bit_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enum_or_bitmask: Mapped[dict | list | None] = mapped_column(JSONVariant, nullable=True)
    extra_fields: Mapped[dict | None] = mapped_column(JSONVariant, nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)

    accepted_registers: Mapped[list["AcceptedRegister"]] = relationship(
        back_populates="register", cascade="all, delete-orphan"
    )
    rejected_registers: Mapped[list["RejectedRegister"]] = relationship(
        back_populates="register", cascade="all, delete-orphan"
    )


class AcceptedRegister(Base):
    """Separate PostgreSQL table storing accepted Modbus register/coil links per product."""

    __tablename__ = "accepted_registers"
    __table_args__ = (UniqueConstraint("product_id", "register_id", name="uq_accepted_product_reg"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    register_id: Mapped[int] = mapped_column(
        ForeignKey("registers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingestion_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    selection_reason: Mapped[str] = mapped_column(String(120), default="auto_accepted", nullable=False)
    support_marker: Mapped[str | None] = mapped_column(String(16), nullable=True)
    product_overrides: Mapped[dict | None] = mapped_column(JSONVariant, nullable=True)

    product: Mapped["Product"] = relationship(back_populates="accepted_registers")
    register: Mapped["Register"] = relationship(back_populates="accepted_registers")
    job: Mapped["IngestionJob | None"] = relationship(back_populates="accepted_registers")


class RejectedRegister(Base):
    """Separate PostgreSQL table storing rejected Modbus register/coil links per product."""

    __tablename__ = "rejected_registers"
    __table_args__ = (UniqueConstraint("product_id", "register_id", name="uq_rejected_product_reg"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    register_id: Mapped[int] = mapped_column(
        ForeignKey("registers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingestion_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    selection_reason: Mapped[str] = mapped_column(String(120), default="rejected", nullable=False)
    support_marker: Mapped[str | None] = mapped_column(String(16), nullable=True)
    product_overrides: Mapped[dict | None] = mapped_column(JSONVariant, nullable=True)

    product: Mapped["Product"] = relationship(back_populates="rejected_registers")
    register: Mapped["Register"] = relationship(back_populates="rejected_registers")
    job: Mapped["IngestionJob | None"] = relationship(back_populates="rejected_registers")


class ModbusCommand(Base):
    """Canonical Modbus command-interface instruction definition."""

    __tablename__ = "modbus_commands"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    command_number: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    command_tag: Mapped[str | None] = mapped_column(Text, nullable=True)
    command_name: Mapped[str] = mapped_column(Text, nullable=False)
    subsystem: Mapped[str | None] = mapped_column(Text, nullable=True)
    parameters: Mapped[list[str]] = mapped_column(JSONVariant, default=list, nullable=False)
    user_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    unprotected_allowed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    extra_fields: Mapped[dict | None] = mapped_column(JSONVariant, nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)

    product_commands: Mapped[list["ProductCommand"]] = relationship(
        back_populates="command", cascade="all, delete-orphan"
    )


class ProductCommand(Base):
    """Associates a Product model with its supported Modbus command instructions."""

    __tablename__ = "product_commands"
    __table_args__ = (UniqueConstraint("product_id", "command_id", name="uq_product_command"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    command_id: Mapped[int] = mapped_column(
        ForeignKey("modbus_commands.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingestion_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    is_selected: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    selection_reason: Mapped[str] = mapped_column(String(120), default="valid_command", nullable=False)
    support_marker: Mapped[str | None] = mapped_column(String(16), nullable=True)

    product: Mapped["Product"] = relationship(back_populates="product_commands")
    command: Mapped["ModbusCommand"] = relationship(back_populates="product_commands")
    job: Mapped["IngestionJob | None"] = relationship(back_populates="product_commands")


class RangeReferenceData(Base):
    """Stores lookup/reference definitions (data types, unit codes, alarm attributes) per range."""

    __tablename__ = "range_reference_data"
    __table_args__ = (UniqueConstraint("range_id", "ref_type", name="uq_range_ref_type"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    range_id: Mapped[int] = mapped_column(
        ForeignKey("product_ranges.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ref_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entries: Mapped[list[dict]] = mapped_column(JSONVariant, default=list, nullable=False)

    product_range: Mapped["ProductRange"] = relationship(back_populates="reference_data")
