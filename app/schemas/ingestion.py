from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class RegisterCandidateSchema(BaseModel):
    """Normalized register/coil candidate returned in preview and accepted on commit."""

    candidate_id: str
    product_model: str
    source_file: str
    source_location: str
    extraction_method: str = "deterministic"
    support_marker: str | None = None

    address: int
    address_end: int | None = None
    protocol_address: int | None = None
    register_type: str = "holding"
    function_code: str | None = None
    name: str
    display_name: str | None = None
    description: str | None = None
    data_type: str | None = None
    size_words: int | None = None
    scale_factor: str | None = None
    unit: str | None = None
    access_mode: str | None = None
    chapter: str | None = None
    category: str = "measurement"
    default_value: str | None = None
    range_min: str | None = None
    range_max: str | None = None
    range_raw: str | None = None
    non_volatile: bool | None = None
    reference_register: int | None = None
    bit_position: int | None = None
    enum_or_bitmask: dict[str, Any] | list[Any] | None = None
    extra_fields: dict[str, Any] = Field(default_factory=dict)
    enrichment_metadata: dict[str, Any] = Field(default_factory=dict)

    is_selected: bool = True
    selection_reason: str = "valid_register"
    triage_status: str = "needs_preview"
    missing_important_fields: list[str] = Field(default_factory=list)
    confidence: float = 1.0


class CommandCandidateSchema(BaseModel):
    """Normalized Modbus command-interface instruction candidate."""

    candidate_id: str
    product_model: str
    source_file: str
    source_location: str
    support_marker: str | None = None

    command_number: int
    command_tag: str | None = None
    command_name: str
    display_name: str | None = None
    subsystem: str | None = None
    register_type: str | None = None
    function_code: str | None = None
    protocol_address: int | None = None
    register_address: int | None = None
    no_of_registers: int | None = None
    data_type: str | None = None
    access_mode: str | None = None
    description: str | None = None
    parameters: list[str] = Field(default_factory=list)
    user_notes: str | None = None
    unprotected_allowed: bool | None = None
    extra_fields: dict[str, Any] = Field(default_factory=dict)
    enrichment_metadata: dict[str, Any] = Field(default_factory=dict)

    is_selected: bool = True
    selection_reason: str = "valid_command"
    triage_status: str = "needs_preview"
    missing_important_fields: list[str] = Field(default_factory=list)


class FileParseSummary(BaseModel):
    filename: str
    file_type: str
    detected_models: list[str] = Field(default_factory=list)
    total_extracted: int = 0
    selected_count: int = 0
    pending_preview_count: int = 0
    rejected_count: int = 0
    commands_extracted: int = 0
    warnings: list[str] = Field(default_factory=list)


class PreviewResponse(BaseModel):
    job_id: UUID
    status: str
    vendor_name: str
    range_name: str
    requested_models: list[str]
    files: list[FileParseSummary]
    total_candidates: int
    selected_candidates: int
    auto_accepted_registers: int = 0
    pending_preview_registers: int = 0
    auto_rejected_registers: int = 0
    total_commands: int = 0
    selected_commands: int = 0
    auto_accepted_commands: int = 0
    pending_preview_commands: int = 0
    important_fields_analysis: list[dict[str, Any]] = Field(default_factory=list)
    candidates: list[RegisterCandidateSchema]
    commands: list[CommandCandidateSchema] = Field(default_factory=list)
    reference_tables: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)


class CandidateDecision(BaseModel):
    """Allows the user to confirm, choose target table, or edit a candidate before DB commit."""

    candidate_id: str
    is_selected: bool = True
    review_status: Literal["accepted", "rejected"] | None = None
    address: int | None = None
    address_end: int | None = None
    protocol_address: int | None = None
    register_type: str | None = None
    function_code: str | None = None
    name: str | None = None
    display_name: str | None = None
    description: str | None = None
    data_type: str | None = None
    size_words: int | None = None
    scale_factor: str | None = None
    unit: str | None = None
    access_mode: str | None = None
    default_value: str | None = None
    range_min: str | None = None
    range_max: str | None = None
    range_raw: str | None = None
    non_volatile: bool | None = None
    reference_register: int | None = None
    bit_position: int | None = None
    chapter: str | None = None
    category: str | None = None
    extra_fields: dict[str, Any] | None = None


class RegisterUpdateRequest(BaseModel):
    """Payload to manually edit a saved register in accepted_registers or rejected_registers."""

    address: int | None = None
    address_end: int | None = None
    protocol_address: int | None = None
    register_type: str | None = None
    function_code: str | None = None
    name: str | None = None
    display_name: str | None = None
    description: str | None = None
    data_type: str | None = None
    size_words: int | None = None
    scale_factor: str | None = None
    unit: str | None = None
    access_mode: str | None = None
    default_value: str | None = None
    range_min: str | None = None
    range_max: str | None = None
    range_raw: str | None = None
    non_volatile: bool | None = None
    reference_register: int | None = None
    bit_position: int | None = None
    chapter: str | None = None
    category: str | None = None
    extra_fields: dict[str, Any] | None = None
    review_status: Literal["accepted", "rejected"] | None = None


class CommandDecision(BaseModel):
    """Allows toggling a command instruction before DB commit."""

    candidate_id: str
    is_selected: bool


class CommitRequest(BaseModel):
    vendor_name: str | None = None
    range_name: str | None = None
    decisions: list[CandidateDecision] | None = None
    command_decisions: list[CommandDecision] | None = None
    commit_only_selected: bool = True


class CommitResponse(BaseModel):
    job_id: UUID
    status: str
    vendor_id: int
    vendor_name: str
    range_id: int
    range_name: str
    products_saved: list[dict[str, Any]]
    registers_upserted: int
    relations_saved: int
    commands_upserted: int = 0
    command_relations_saved: int = 0
    committed_at: datetime


class RegisterOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    display_name: str
    register_type: str
    function_code: str | None
    protocol_address: int | None = None
    address: int
    size_words: int | None
    data_type: str | None
    access_mode: str | None
    review_status: str = "accepted"
    selection_reason: str | None = None


class CommandOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    command_number: int
    command_tag: str | None
    command_name: str
    display_name: str | None = None
    subsystem: str | None
    register_type: str | None = None
    function_code: str | None = None
    protocol_address: int | None = None
    register_address: int | None = None
    no_of_registers: int | None = None
    data_type: str | None = None
    access_mode: str | None = None
    description: str | None = None
    parameters: list[str]
    user_notes: str | None
    unprotected_allowed: bool | None
    extra_fields: dict[str, Any] | None = None
    enrichment_metadata: dict[str, Any] | None = None
    selection_reason: str | None = None


class CommandUpdateRequest(BaseModel):
    """Payload to manually edit a saved command instruction."""

    command_number: int | None = None
    command_tag: str | None = None
    command_name: str | None = None
    display_name: str | None = None
    subsystem: str | None = None
    register_type: str | None = None
    function_code: str | None = None
    protocol_address: int | None = None
    register_address: int | None = None
    no_of_registers: int | None = None
    data_type: str | None = None
    access_mode: str | None = None
    description: str | None = None
    parameters: list[str] | None = None
    user_notes: str | None = None
    unprotected_allowed: bool | None = None


class ReviewStatusUpdateRequest(BaseModel):
    review_status: Literal["accepted", "rejected"]


class ProductSummaryOut(BaseModel):
    product_id: int
    model_name: str
    version: str | None
    range_id: int
    range_name: str
    vendor_id: int
    vendor_name: str
    register_count: int
    accepted_register_count: int = 0
    rejected_register_count: int = 0
    command_count: int = 0
