from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
import re
from typing import Any

from app.config import get_settings
from app.services.llm_client import post_llm_json
from app.services.parsers.base import ExtractedCommandCandidate, ExtractedRegisterCandidate

_RESERVED_RE = re.compile(
    r"\b(?:reserved|not\s+used|unused|spare|do\s+not\s+use|future\s+use|obsolete)\b",
    re.IGNORECASE,
)

# Priority order when picking important semantic fields stored in DB
_REGISTER_FIELD_PRIORITY: tuple[str, ...] = (
    "data_type",
    "access_mode",
    "size_words",
    "function_code",
)

_ALL_MEASURED_REGISTER_FIELDS: tuple[str, ...] = (
    "data_type",
    "access_mode",
    "size_words",
    "function_code",
    "range",
    "unit",
    "scale_factor",
    "description",
    "default_value",
    "reference_register",
    "bit_position",
)

_COIL_FIELD_PRIORITY: tuple[str, ...] = (
    "access_mode",
    "data_type",
    "size_words",
    "function_code",
)

_COMMAND_FIELD_PRIORITY: tuple[str, ...] = (
    "command_tag",
    "parameters",
    "register_address",
    "function_code",
    "register_type",
    "data_type",
    "no_of_registers",
    "access_mode",
    "subsystem",
    "user_notes",
)


@dataclass
class ImportantFieldsReport:
    """Dynamically determined completeness criteria for a document table group."""

    table_group: str
    important_fields: list[str]
    analysis_method: str
    rationale: str
    field_coverage: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_group": self.table_group,
            "important_fields": self.important_fields,
            "analysis_method": self.analysis_method,
            "rationale": self.rationale,
            "field_coverage": self.field_coverage,
        }


def is_register_field_populated(cand: ExtractedRegisterCandidate, field_key: str) -> bool:
    """Check whether a normalized or custom field has a usable value (including enriched values)."""
    if field_key == "range":
        return bool(cand.range_raw or cand.range_min or cand.range_max)
    if field_key.startswith("extra:"):
        extra_key = field_key[6:]
        val = (cand.extra_fields or {}).get(extra_key)
        return val is not None and str(val).strip() != ""
    if field_key == "enum_or_bitmask":
        return bool(cand.enum_or_bitmask)
    val = getattr(cand, field_key, None)
    if val is None:
        return False
    if isinstance(val, str):
        return val.strip() != ""
    return True


def is_command_field_populated(cmd: ExtractedCommandCandidate, field_key: str) -> bool:
    """Check whether a normalized or custom field has a usable value (including enriched values)."""
    if field_key.startswith("extra:"):
        extra_key = field_key[6:]
        val = (cmd.extra_fields or {}).get(extra_key)
        return val is not None and str(val).strip() != ""
    if field_key == "parameters":
        return bool(cmd.parameters)
    val = getattr(cmd, field_key, None)
    if val is None:
        return False
    if isinstance(val, str):
        return val.strip() != ""
    return True


def analyze_register_groups(
    candidates: list[ExtractedRegisterCandidate],
) -> dict[tuple[str, str], ImportantFieldsReport]:
    """Analyze each (source_file, register_type) group to dynamically select its important fields."""
    by_group: dict[tuple[str, str], list[ExtractedRegisterCandidate]] = {}
    for cand in candidates:
        by_group.setdefault((cand.source_file, cand.register_type), []).append(cand)

    reports: dict[tuple[str, str], ImportantFieldsReport] = {}
    group_specs: list[dict[str, Any]] = []
    for (source_file, reg_type), rows in by_group.items():
        non_reserved = [
            r
            for r in rows
            if (r.support_marker or "").strip().upper() not in ("R", "NOT_SUPPORTED")
            and not _RESERVED_RE.search(f"{r.name} {r.description or ''}".strip())
        ]
        pool = non_reserved if non_reserved else rows
        extra_keys = _collect_extra_keys(pool)

        if reg_type == "coil":
            candidate_fields = ["address", "name", *_COIL_FIELD_PRIORITY, *[f"extra:{k}" for k in extra_keys]]
            priority_list = _COIL_FIELD_PRIORITY
            mandatory = ["address", "name"]
        else:
            candidate_fields = ["address", "name", *_ALL_MEASURED_REGISTER_FIELDS, *[f"extra:{k}" for k in extra_keys]]
            priority_list = _REGISTER_FIELD_PRIORITY
            mandatory = ["address", "name"]

        coverage = _compute_fill_rates(pool, candidate_fields, is_register_field_populated)
        samples = [_register_sample(r, extra_keys) for r in pool[:5]]
        group_label = f"{source_file} :: {reg_type}"
        group_specs.append({
            "key": (source_file, reg_type),
            "label": group_label,
            "pool_len": len(pool),
            "coverage": coverage,
            "samples": samples,
            "mandatory": mandatory,
            "priority_list": priority_list,
            "extra_keys": extra_keys,
        })

    settings = get_settings()
    llm_results: dict[tuple[str, str], ImportantFieldsReport | None] = {}
    if settings.llm_api_key and settings.llm_api_key.strip() and len(group_specs) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(group_specs))) as pool_exec:
            futs = {
                spec["key"]: pool_exec.submit(
                    _try_llm_select_important_fields,
                    table_group=spec["label"],
                    row_count=spec["pool_len"],
                    coverage=spec["coverage"],
                    samples=spec["samples"],
                    mandatory=spec["mandatory"],
                )
                for spec in group_specs
            }
            for k, fut in futs.items():
                llm_results[k] = fut.result()
    else:
        for spec in group_specs:
            llm_results[spec["key"]] = _try_llm_select_important_fields(
                table_group=spec["label"],
                row_count=spec["pool_len"],
                coverage=spec["coverage"],
                samples=spec["samples"],
                mandatory=spec["mandatory"],
            )

    for spec in group_specs:
        k = spec["key"]
        llm_result = llm_results.get(k)
        if llm_result is not None:
            reports[k] = llm_result
            continue

        selected = _select_fields_by_schema_profile(
            coverage=spec["coverage"],
            priority_order=spec["priority_list"],
            mandatory=spec["mandatory"],
            extra_fields=[f"extra:{ek}" for ek in spec["extra_keys"]],
        )
        readable_extra = [f[6:] if f.startswith("extra:") else f for f in selected]
        reports[k] = ImportantFieldsReport(
            table_group=spec["label"],
            important_fields=selected,
            analysis_method="heuristic",
            rationale=(
                f"Auto-selected {len(selected)} core/high-coverage fields (>=55% populated across "
                f"{spec['pool_len']} valid {spec['label']} rows): {', '.join(readable_extra)}."
            ),
            field_coverage=spec["coverage"],
        )
    return reports


def analyze_command_group(
    commands: list[ExtractedCommandCandidate],
) -> ImportantFieldsReport | None:
    """Analyze command rows to dynamically select important command fields."""
    if not commands:
        return None
    extra_keys = _collect_extra_keys(commands)
    candidate_fields = ["command_number", "command_name", *_COMMAND_FIELD_PRIORITY, *[f"extra:{k}" for k in extra_keys]]
    mandatory = ["command_number", "command_name"]
    coverage = _compute_fill_rates(commands, candidate_fields, is_command_field_populated)
    samples = [_command_sample(c, extra_keys) for c in commands[:5]]

    llm_result = _try_llm_select_important_fields(
        table_group="commands",
        row_count=len(commands),
        coverage=coverage,
        samples=samples,
        mandatory=mandatory,
    )
    if llm_result is not None:
        return llm_result

    selected = _select_fields_by_schema_profile(
        coverage=coverage,
        priority_order=_COMMAND_FIELD_PRIORITY,
        mandatory=mandatory,
        extra_fields=[f"extra:{k}" for k in extra_keys],
    )
    readable = [f[6:] if f.startswith("extra:") else f for f in selected]
    return ImportantFieldsReport(
        table_group="commands",
        important_fields=selected,
        analysis_method="heuristic",
        rationale=(
            f"Auto-selected {len(selected)} core/high-coverage fields (>=70% populated across "
            f"{len(commands)} command rows): {', '.join(readable)}."
        ),
        field_coverage=coverage,
    )


def _collect_extra_keys(rows: list[Any]) -> list[str]:
    counts: Counter[str] = Counter()
    for r in rows:
        for k, v in (getattr(r, "extra_fields", None) or {}).items():
            if v is not None and str(v).strip() != "":
                counts[k] += 1
    return [k for k, _ in counts.most_common()]


def _compute_fill_rates(rows: list[Any], fields: list[str], checker) -> dict[str, float]:
    sample_rows = rows[:: max(1, len(rows) // 2000)] if len(rows) > 2000 else rows
    total = max(len(sample_rows), 1)
    rates: dict[str, float] = {}
    for f in fields:
        filled = sum(1 for r in sample_rows if checker(r, f))
        if filled > 0:
            rates[f] = round(filled / total, 4)
    return rates


_SPARSE_OPTIONAL_FIELDS = {"unit", "description", "default_value", "user_notes"}


def _select_fields_by_schema_profile(
    coverage: dict[str, float],
    priority_order: tuple[str, ...],
    mandatory: list[str],
    extra_fields: list[str],
) -> list[str]:
    selected: list[str] = list(mandatory)
    # Require >= 85% coverage for context-dependent fields (unit/notes/default), >= 60% for structural metadata
    for f in priority_order:
        threshold = 0.85 if f in _SPARSE_OPTIONAL_FIELDS else 0.60
        if coverage.get(f, 0.0) >= threshold and f not in selected:
            selected.append(f)
    return selected


def _register_sample(cand: ExtractedRegisterCandidate, extra_keys: list[str]) -> dict[str, Any]:
    sample: dict[str, Any] = {
        "address": cand.address,
        "name": cand.name,
        "data_type": cand.data_type,
        "size_words": cand.size_words,
        "access_mode": cand.access_mode,
        "range": cand.range_raw or (f"{cand.range_min}-{cand.range_max}" if cand.range_min or cand.range_max else None),
        "unit": cand.unit,
        "scale_factor": cand.scale_factor,
        "description": (cand.description or "")[:80] or None,
        "reference_register": cand.reference_register,
        "bit_position": cand.bit_position,
    }
    for k in extra_keys[:4]:
        sample[f"extra:{k}"] = (cand.extra_fields or {}).get(k)
    return {k: v for k, v in sample.items() if v is not None}


def _command_sample(cmd: ExtractedCommandCandidate, extra_keys: list[str]) -> dict[str, Any]:
    sample: dict[str, Any] = {
        "command_number": cmd.command_number,
        "command_name": cmd.command_name,
        "command_tag": cmd.command_tag,
        "subsystem": cmd.subsystem,
        "register_type": cmd.register_type,
        "function_code": cmd.function_code,
        "register_address": cmd.register_address,
        "no_of_registers": cmd.no_of_registers,
        "data_type": cmd.data_type,
        "access_mode": cmd.access_mode,
        "parameters": cmd.parameters[:3] if cmd.parameters else None,
        "user_notes": (cmd.user_notes or "")[:80] or None,
    }
    for k in extra_keys[:4]:
        sample[f"extra:{k}"] = (cmd.extra_fields or {}).get(k)
    return {k: v for k, v in sample.items() if v is not None}


def _try_llm_select_important_fields(
    table_group: str,
    row_count: int,
    coverage: dict[str, float],
    samples: list[dict[str, Any]],
    mandatory: list[str],
) -> ImportantFieldsReport | None:
    """Use configured OpenAI-compatible LLM when API key exists to choose important fields from schema."""
    settings = get_settings()
    if not settings.llm_api_key or not settings.llm_api_key.strip():
        return None

    available_keys = list(coverage.keys())
    is_command_group = table_group == "commands"
    core_candidates_desc = (
        "('command_number', 'command_name', 'command_tag', 'subsystem', 'parameters', "
        "'register_type', 'function_code', 'register_address', 'no_of_registers', 'data_type', 'user_notes')"
        if is_command_group
        else "('address', 'name', 'register_type', 'function_code', 'data_type', 'size_words', 'access_mode')"
    )
    prompt = {
        "task": (
            f"Analyze this Modbus table schema and select ONLY from core stored fields {core_candidates_desc} "
            "that are essential for auto-acceptance without manual preview. "
            "Include all well-populated core structural fields (typically >= 60% fill ratio) rather than stopping at just identifiers. "
            "Do NOT select optional display/reference columns like 'unit', 'scale_factor', 'range', 'description', or 'extra:*'."
        ),
        "table_group": table_group,
        "row_count": row_count,
        "mandatory_identifiers": mandatory,
        "available_fields_fill_ratio": coverage,
        "sample_rows": samples,
        "response_format": {"important_fields": ["..."], "rationale": "short explanation"},
    }
    try:
        parsed = post_llm_json(
            (
                "You are a Modbus engineering data analyst. Return valid JSON only with keys "
                "'important_fields' (list of exact field keys from available_fields_fill_ratio) "
                "and 'rationale' (string)."
            ),
            json.dumps(prompt, ensure_ascii=False),
            timeout=15.0,
        )
        raw_fields = parsed.get("important_fields") or []
        valid_set = set(available_keys) | set(mandatory)
        chosen = list(mandatory)
        for item in raw_fields:
            if isinstance(item, str) and item in valid_set and item not in chosen:
                chosen.append(item)
        if not chosen:
            return None
        structural_pool = (
            _COMMAND_FIELD_PRIORITY
            if is_command_group
            else ("data_type", "access_mode", "size_words", "function_code", "register_type")
        )
        has_populated_structural = any(
            f not in mandatory and coverage.get(f, 0.0) >= 0.60
            for f in structural_pool
        )
        if len(chosen) <= len(mandatory) and has_populated_structural:
            return None
        return ImportantFieldsReport(
            table_group=table_group,
            important_fields=chosen,
            analysis_method="llm",
            rationale=str(parsed.get("rationale") or f"LLM selected fields for {table_group}."),
            field_coverage=coverage,
        )
    except Exception:
        return None
