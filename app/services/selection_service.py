import re

from app.schemas.ingestion import CommandCandidateSchema, RegisterCandidateSchema
from app.services.parsers.base import (
    ExtractedCommandCandidate,
    ExtractedRegisterCandidate,
    normalize_header,
)
from app.services.schema_analyzer import (
    ImportantFieldsReport,
    analyze_command_group,
    analyze_register_groups,
    is_command_field_populated,
    is_register_field_populated,
)

_RESERVED_PATTERNS = re.compile(
    r"\b(?:reserved|not\s+used|unused|spare|do\s+not\s+use|future\s+use|obsolete)\b",
    re.IGNORECASE,
)

_CONTROL_KEYWORDS = ("command", "reset", "clear", "control", "relay", "trip", "coil", "trigger")
_SETTINGS_KEYWORDS = (
    "setting",
    "setup",
    "config",
    "configuration",
    "baud",
    "parity",
    "calibration",
    "ratio",
    "nominal",
    "threshold",
    "password",
    "timezone",
    "date",
    "time",
)
_DIAGNOSTIC_KEYWORDS = (
    "alarm",
    "diag",
    "diagnostic",
    "status",
    "fault",
    "error",
    "event",
    "health",
    "trip",
)


def select_and_classify_candidates(
    raw_candidates: list[ExtractedRegisterCandidate],
    reports: dict[tuple[str, str], ImportantFieldsReport] | None = None,
) -> tuple[list[RegisterCandidateSchema], dict[tuple[str, str], ImportantFieldsReport]]:
    """
    Deduplicate, classify, analyze schema importance, and triage Modbus registers/coils.

    Complete valid rows -> triage_status='auto_accepted' (saved directly without preview).
    Incomplete valid rows -> triage_status='needs_preview' (staged for manual confirmation).
    Reserved/heading rows -> triage_status='auto_rejected' (stored directly in Rejected subtable).
    """
    deduped = _deduplicate_candidates(raw_candidates)
    group_reports = reports if reports is not None else analyze_register_groups(deduped)
    results: list[RegisterCandidateSchema] = []
    cat_cache: dict[tuple[str | None, str, str | None, str | None, str], str] = {}

    for idx, cand in enumerate(deduped, start=1):
        cat_key = (cand.chapter, cand.name, cand.description, cand.access_mode, cand.register_type)
        category = cat_cache.get(cat_key)
        if category is None:
            category = classify_register_category(cand)
            cat_cache[cat_key] = category
        report = group_reports.get((cand.source_file, cand.register_type))
        important_fields = report.important_fields if report else ["address", "name"]
        is_selected, triage_status, missing, selection_reason = _evaluate_selection(
            cand, category, important_fields
        )

        results.append(
            RegisterCandidateSchema(
                candidate_id=f"cand_{idx:05d}",
                product_model=cand.product_model,
                source_file=cand.source_file,
                source_location=cand.source_location,
                extraction_method=cand.extraction_method,
                support_marker=cand.support_marker,
                address=cand.address,
                address_end=cand.address_end,
                protocol_address=cand.protocol_address,
                register_type=cand.register_type,
                function_code=cand.function_code,
                name=cand.name,
                display_name=cand.display_name,
                description=cand.description,
                data_type=cand.data_type,
                size_words=cand.size_words,
                scale_factor=cand.scale_factor,
                unit=cand.unit,
                access_mode=cand.access_mode,
                chapter=cand.chapter,
                category=category,
                default_value=cand.default_value,
                range_min=cand.range_min,
                range_max=cand.range_max,
                range_raw=cand.range_raw,
                non_volatile=cand.non_volatile,
                reference_register=cand.reference_register,
                bit_position=cand.bit_position,
                enum_or_bitmask=cand.enum_or_bitmask,
                extra_fields=cand.extra_fields,
                enrichment_metadata=cand.enrichment_metadata,
                is_selected=is_selected,
                selection_reason=selection_reason[:118],
                triage_status=triage_status,
                missing_important_fields=missing,
                confidence=cand.confidence,
            )
        )

    deduped.clear()
    return results, group_reports


def select_and_classify_commands(
    raw_commands: list[ExtractedCommandCandidate],
    report: ImportantFieldsReport | None = None,
) -> tuple[list[CommandCandidateSchema], ImportantFieldsReport | None]:
    """Deduplicate, analyze command schema importance, and triage commands."""
    seen: set[tuple[str, int, str]] = set()
    deduped: list[ExtractedCommandCandidate] = []
    for cmd in raw_commands:
        key = (normalize_header(cmd.product_model), cmd.command_number, normalize_header(cmd.command_name))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(cmd)

    cmd_report = report if report is not None else analyze_command_group(deduped)
    important_fields = cmd_report.important_fields if cmd_report else ["command_number", "command_name"]
    results: list[CommandCandidateSchema] = []

    for idx, cmd in enumerate(deduped, start=1):
        missing = [
            f[6:] if f.startswith("extra:") else f
            for f in important_fields
            if not is_command_field_populated(cmd, f)
        ]
        if not missing:
            triage_status = "auto_accepted"
            reason = "auto_accepted_command"
        else:
            triage_status = "needs_preview"
            reason = ("missing:" + ",".join(missing))[:118]

        results.append(
            CommandCandidateSchema(
                candidate_id=f"cmd_{idx:05d}",
                product_model=cmd.product_model,
                source_file=cmd.source_file,
                source_location=cmd.source_location,
                support_marker=cmd.support_marker,
                command_number=cmd.command_number,
                command_tag=cmd.command_tag,
                command_name=cmd.command_name,
                display_name=cmd.display_name,
                subsystem=cmd.subsystem,
                register_type=cmd.register_type,
                function_code=cmd.function_code,
                protocol_address=cmd.protocol_address,
                register_address=cmd.register_address,
                no_of_registers=cmd.no_of_registers,
                data_type=cmd.data_type,
                access_mode=cmd.access_mode,
                description=cmd.description,
                parameters=cmd.parameters,
                user_notes=cmd.user_notes,
                unprotected_allowed=cmd.unprotected_allowed,
                extra_fields=cmd.extra_fields,
                enrichment_metadata=cmd.enrichment_metadata,
                is_selected=True,
                selection_reason=reason,
                triage_status=triage_status,
                missing_important_fields=missing,
            )
        )
    return results, cmd_report


def classify_register_category(cand: ExtractedRegisterCandidate) -> str:
    """Infer register category from chapter, name, description, and access mode."""
    haystack = " ".join(part.lower() for part in (cand.chapter, cand.name, cand.description) if part)
    if cand.register_type == "coil" or any(kw in haystack for kw in _CONTROL_KEYWORDS):
        return "control"
    if cand.access_mode in ("W", "R/W", "RWC") or any(kw in haystack for kw in _SETTINGS_KEYWORDS):
        return "settings"
    if any(kw in haystack for kw in _DIAGNOSTIC_KEYWORDS):
        return "diagnostics"
    return "measurement"


def _evaluate_selection(
    cand: ExtractedRegisterCandidate,
    category: str,
    important_fields: list[str],
) -> tuple[bool, str, list[str], str]:
    marker_norm = (cand.support_marker or "").strip().upper()
    if marker_norm == "R":
        return False, "auto_rejected", [], "reserved_for_model"
    if marker_norm == "NOT_SUPPORTED":
        return False, "auto_rejected", [], "not_supported_for_model"

    text_to_check = f"{cand.name} {cand.description or ''}".strip()
    if _RESERVED_PATTERNS.search(text_to_check):
        return False, "auto_rejected", [], "reserved_or_unused"

    has_metadata = any(
        val is not None
        for val in (
            cand.data_type,
            cand.size_words,
            cand.unit,
            cand.scale_factor,
            cand.access_mode,
            cand.reference_register,
        )
    )
    if not has_metadata and len(cand.name.split()) > 12:
        return False, "auto_rejected", [], "likely_note_or_heading"

    missing = [
        f[6:] if f.startswith("extra:") else f
        for f in important_fields
        if not is_register_field_populated(cand, f)
    ]
    if not missing:
        return True, "auto_accepted", [], f"auto_accepted_{category}"

    return True, "needs_preview", missing, ("missing:" + ",".join(missing))[:118]


def _deduplicate_candidates(
    candidates: list[ExtractedRegisterCandidate],
) -> list[ExtractedRegisterCandidate]:
    """Keep the richest candidate when the same product/address/register_type/name appears twice."""
    best_by_key: dict[tuple[str, int, str, str], ExtractedRegisterCandidate] = {}
    ordered_keys: list[tuple[str, int, str, str]] = []

    for cand in candidates:
        key = (
            normalize_header(cand.product_model),
            cand.address,
            cand.register_type,
            normalize_header(cand.name),
        )
        if key not in best_by_key:
            best_by_key[key] = cand
            ordered_keys.append(key)
        elif _richness_score(cand) > _richness_score(best_by_key[key]):
            best_by_key[key] = cand

    return [best_by_key[k] for k in ordered_keys]


def _richness_score(cand: ExtractedRegisterCandidate) -> tuple[int, float, int]:
    is_supported = 0 if (cand.support_marker or "").strip().upper() in ("R", "NOT_SUPPORTED") else 1
    populated = sum(
        1
        for v in (
            cand.description,
            cand.data_type,
            cand.size_words,
            cand.scale_factor,
            cand.unit,
            cand.access_mode,
            cand.chapter,
            cand.default_value,
            cand.range_raw,
        )
        if v is not None
    )
    return (is_supported, cand.confidence, populated)
