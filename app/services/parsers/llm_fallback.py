from concurrent.futures import ThreadPoolExecutor
import json
import re
from typing import Any

from app.config import get_settings
from app.services.llm_client import post_llm_json
from app.services.parsers.base import (
    ExtractedCommandCandidate,
    ExtractedRegisterCandidate,
    clean_multiline_str,
    clean_str,
    infer_size_words,
    normalize_access_mode,
    normalize_data_type,
    parse_address_value,
    parse_range_bounds,
    resolve_register_type,
)
from app.services.parsers.tabular import (
    detect_product_columns,
    parse_coil_row,
    parse_register_row,
    select_product_columns,
)

_REGISTER_TOKEN_RE = re.compile(r"(?:0x[0-9a-fA-F]+|\b\d{1,5}\b)")
_NON_REGISTER_SHEET_NAMES = {
    "revision",
    "revisions",
    "changelog",
    "history",
    "about",
    "cover",
    "toc",
    "table of contents",
    "contents",
    "legend",
    "references",
    "reference",
    "glossary",
    "notes",
    "alarm attributes",
    "event codes",
    "data types",
    "unit codes",
    "units codes",
}
_EXCEL_CHUNK_SIZE = 40
_EXCEL_MAX_FALLBACK_ROWS = 200
_EXCEL_HEADER_PREVIEW_ROWS = 15

_ALLOWED_REGISTER_FIELDS = {
    "address",
    "address_end",
    "register_type",
    "function_code",
    "name",
    "description",
    "user_notes",
    "data_type",
    "size_words",
    "access_mode",
    "unit",
    "scale_factor",
    "range_raw",
    "range_min",
    "range_max",
    "default_value",
    "non_volatile",
    "chapter",
    "sub_cat_1",
    "sub_cat_2",
}
_ALLOWED_COIL_FIELDS = _ALLOWED_REGISTER_FIELDS | {"coil_address", "reference_register", "bit_position", "publish"}


def _post_llm_json(system_prompt: str, user_content: str, timeout: float = 15.0) -> dict[str, Any]:
    """Call shared IPv4 keep-alive LLM client and parse JSON response."""
    return post_llm_json(system_prompt, user_content, timeout=timeout)


def _build_llm_register_candidate(
    item: dict[str, Any],
    source_file: str,
    source_location: str,
    product_model: str,
    section_label: str = "",
    extraction_method: str = "llm_fallback",
    confidence: float = 0.75,
) -> ExtractedRegisterCandidate | None:
    """Convert one LLM-extracted JSON item into an ExtractedRegisterCandidate."""
    addr, end_addr, inferred_type = parse_address_value(item.get("address"))
    name = clean_str(item.get("name"))
    if addr is None or not name:
        return None
    dt = normalize_data_type(item.get("data_type"))
    sz = infer_size_words(dt, item.get("size_words"))
    explicit_type = clean_str(item.get("register_type"))
    chapter = clean_str(item.get("chapter")) or section_label or None
    reg_type = resolve_register_type(
        address=addr,
        explicit_type=explicit_type,
        inferred_from_address=inferred_type,
        section_text=f"{chapter or ''} {name}",
    )
    range_min, range_max, range_raw = parse_range_bounds(item.get("range"))
    return ExtractedRegisterCandidate(
        product_model=product_model,
        source_file=source_file,
        source_location=source_location,
        address=addr,
        address_end=end_addr or (addr + sz - 1 if sz and sz > 1 else None),
        register_type=reg_type,
        function_code=clean_str(item.get("function_code")),
        name=name[:255],
        description=clean_multiline_str(item.get("description")),
        data_type=dt,
        size_words=sz,
        scale_factor=clean_str(item.get("scale_factor")),
        unit=clean_str(item.get("unit")),
        access_mode=normalize_access_mode(item.get("access_mode")),
        chapter=chapter[:255] if chapter else None,
        default_value=clean_multiline_str(item.get("default_value")),
        range_min=range_min,
        range_max=range_max,
        range_raw=range_raw,
        extraction_method=extraction_method,
        confidence=confidence,
    )


def extract_registers_via_llm(
    page_texts: dict[int, str],
    source_file: str,
    product_model: str,
) -> tuple[list[ExtractedRegisterCandidate], list[str]]:
    """
    Optional OpenAI-compatible LLM fallback for unstructured PDF pages.

    Returns empty list immediately if LLM_FALLBACK_ENABLED is False or LLM_API_KEY is missing.
    """
    settings = get_settings()
    if not settings.llm_fallback_enabled or not settings.llm_api_key or not page_texts:
        return [], []

    candidates: list[ExtractedRegisterCandidate] = []
    warnings: list[str] = []

    system_prompt = (
        "Extract Modbus register or coil entries from the provided documentation text. "
        "Return a JSON object with key 'registers' containing objects with keys: "
        "address (int), name (str), description (str|null), data_type (str|null), "
        "size_words (int|null), scale_factor (str|null), unit (str|null), "
        "access_mode ('R'|'W'|'R/W'|null), range (str|null), default_value (str|null), "
        "chapter (str|null), register_type ('holding'|'input'|'coil'|'discrete_input'|null)."
    )

    def _process_page(item: tuple[int, str]) -> tuple[list[ExtractedRegisterCandidate], str | None]:
        page_num, text = item
        try:
            parsed = _post_llm_json(system_prompt, text[:12000], timeout=20.0)
            page_cands: list[ExtractedRegisterCandidate] = []
            for idx, obj in enumerate(parsed.get("registers", []), start=1):
                if not isinstance(obj, dict):
                    continue
                cand = _build_llm_register_candidate(
                    item=obj,
                    source_file=source_file,
                    source_location=f"page:{page_num}:llm:{idx}",
                    product_model=product_model,
                )
                if cand is not None:
                    page_cands.append(cand)
            return page_cands, None
        except Exception as exc:
            return [], f"LLM fallback failed on page {page_num} of '{source_file}': {exc}"

    items = list(page_texts.items())
    if len(items) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(items))) as pool:
            for page_cands, warn in pool.map(_process_page, items):
                candidates.extend(page_cands)
                if warn:
                    warnings.append(warn)
    else:
        page_cands, warn = _process_page(items[0])
        candidates.extend(page_cands)
        if warn:
            warnings.append(warn)

    return candidates, warnings


def _try_llm_map_tabular_header(
    sheet_name: str,
    rows: list[list[Any]],
    non_empty_rows: list[tuple[int, list[Any]]],
    requested_models: list[str],
    fallback_models: list[str],
    source_file: str,
) -> tuple[list[ExtractedRegisterCandidate], list[str]]:
    """Ask LLM once on <=15 sample rows to map non-standard Excel/CSV headers, then parse all rows in Python."""
    preview_rows = [
        {
            "row_idx": row_idx,
            "cells": {
                str(col_idx): str(val).strip()[:80]
                for col_idx, val in enumerate(row)
                if clean_str(val) is not None
            },
        }
        for row_idx, row in non_empty_rows[:_EXCEL_HEADER_PREVIEW_ROWS]
    ]
    system_prompt = (
        "You inspect spreadsheet/CSV preview rows for Modbus registers or coils (NOT commands). "
        "If there is a header row for a Modbus register or coil table, return JSON: "
        "{'table_type': 'registers'|'coils'|'none', 'header_row_idx': int|null, "
        "'field_cols': {canonical_field: column_index_int}, 'product_cols': {column_index_str: model_name}}. "
        "Allowed canonical_field keys: address, coil_address, address_end, register_type, function_code, "
        "name, description, user_notes, data_type, size_words, access_mode, unit, scale_factor, range_raw, "
        "default_value, non_volatile, reference_register, bit_position, publish, chapter. "
        "If there is no tabular header (or it is only commands/prose/notes), return {'table_type': 'none'}."
    )
    payload = json.dumps({"sheet_name": sheet_name, "preview_rows": preview_rows}, ensure_ascii=False)
    parsed = _post_llm_json(system_prompt, payload, timeout=25.0)
    table_type = str(parsed.get("table_type") or "none").lower()
    if table_type not in ("registers", "coils"):
        return [], []

    header_row_idx = parsed.get("header_row_idx")
    if not isinstance(header_row_idx, int) or header_row_idx < 0 or header_row_idx >= len(rows):
        return [], []

    header_row = rows[header_row_idx]
    allowed = _ALLOWED_COIL_FIELDS if table_type == "coils" else _ALLOWED_REGISTER_FIELDS
    raw_fields = parsed.get("field_cols") or {}
    field_cols: dict[str, int] = {}
    for k, v in raw_fields.items():
        canon_k = "range_raw" if k == "range" else k
        if canon_k not in allowed:
            continue
        try:
            col_idx = int(v)
        except (TypeError, ValueError):
            continue
        if 0 <= col_idx < len(header_row):
            field_cols.setdefault(canon_k, col_idx)

    has_addr = "address" in field_cols or (table_type == "coils" and "coil_address" in field_cols)
    has_label = "name" in field_cols or "description" in field_cols
    if not (has_addr and has_label):
        return [], []

    llm_product_cols: dict[int, str] = {}
    for col_s, model_s in (parsed.get("product_cols") or {}).items():
        try:
            col_idx = int(col_s)
        except (TypeError, ValueError):
            continue
        model_clean = clean_str(model_s)
        if 0 <= col_idx < len(header_row) and model_clean:
            llm_product_cols[col_idx] = model_clean

    mapped_indices = set(field_cols.values()) | set(llm_product_cols.keys())
    unmapped = {
        idx: clean_str(cell)
        for idx, cell in enumerate(header_row)
        if idx not in mapped_indices and clean_str(cell) is not None
    }
    sample_rows = rows[header_row_idx + 1 : header_row_idx + 41]
    detected_product_cols = detect_product_columns(unmapped, sample_rows, requested_models)
    merged_product_cols = {**llm_product_cols, **detected_product_cols}
    active_product_cols = select_product_columns(merged_product_cols, requested_models)
    extra_cols = {idx: hdr for idx, hdr in unmapped.items() if idx not in active_product_cols}

    parsed_rows: list[ExtractedRegisterCandidate] = []
    cur_cat: str | None = None
    cur_sub1: str | None = None
    cur_sub2: str | None = None

    for rel_idx, row in enumerate(rows[header_row_idx + 1 :], start=header_row_idx + 2):
        if table_type == "coils":
            items, cur_cat, cur_sub1, cur_sub2 = parse_coil_row(
                row=row,
                source_file=source_file,
                source_location=f"{sheet_name}!row:{rel_idx}",
                section_label=sheet_name,
                field_cols=field_cols,
                product_cols=active_product_cols,
                fallback_models=fallback_models,
                cur_cat=cur_cat,
                cur_sub1=cur_sub1,
                cur_sub2=cur_sub2,
                extra_cols=extra_cols,
                extraction_method="llm_header_map",
                confidence=0.85,
            )
        else:
            items, cur_cat, cur_sub1, cur_sub2 = parse_register_row(
                row=row,
                source_file=source_file,
                source_location=f"{sheet_name}!row:{rel_idx}",
                section_label=sheet_name,
                field_cols=field_cols,
                product_cols=active_product_cols,
                fallback_models=fallback_models,
                cur_cat=cur_cat,
                cur_sub1=cur_sub1,
                cur_sub2=cur_sub2,
                extra_cols=extra_cols,
                extraction_method="llm_header_map",
                confidence=0.85,
            )
        parsed_rows.extend(items)

    return parsed_rows, []


def extract_tabular_sheet_via_llm(
    sheet_name: str,
    rows: list[list[Any]],
    source_file: str,
    requested_models: list[str],
    fallback_models: list[str],
) -> tuple[list[ExtractedRegisterCandidate], list[str]]:
    """
    Hybrid Excel/CSV LLM fallback for unrecognized sheets (Registers & Coils only):
      1. Try mapping custom column headers using <=15 rows, then parse all rows locally.
      2. If no tabular header exists and sheet contains numeric address-like tokens,
         extract up to 200 rows in 40-row chunks (early-stopping if chunk 1 yields 0 items).
    """
    settings = get_settings()
    if not settings.llm_fallback_enabled or not settings.llm_api_key or not settings.llm_api_key.strip():
        return [], []

    if re.sub(r"[\s_-]+", " ", sheet_name.strip().lower()) in _NON_REGISTER_SHEET_NAMES:
        return [], []

    non_empty_rows = [(idx, row) for idx, row in enumerate(rows) if any(clean_str(c) is not None for c in row)]
    if not non_empty_rows:
        return [], []

    # Skip pure prose/cover/notes sheets with no numeric register-like tokens (0 LLM calls)
    sample_text = " ".join(
        str(c) for _, row in non_empty_rows[:_EXCEL_MAX_FALLBACK_ROWS] for c in row if clean_str(c) is not None
    )
    if not _REGISTER_TOKEN_RE.search(sample_text):
        return [], []

    warnings: list[str] = []
    try:
        mapped_cands, map_warns = _try_llm_map_tabular_header(
            sheet_name=sheet_name,
            rows=rows,
            non_empty_rows=non_empty_rows,
            requested_models=requested_models,
            fallback_models=fallback_models,
            source_file=source_file,
        )
        warnings.extend(map_warns)
        if mapped_cands:
            return mapped_cands, warnings
    except Exception as exc:
        warnings.append(f"LLM header mapping failed on '{sheet_name}' in '{source_file}': {exc}")

    capped_rows = non_empty_rows[:_EXCEL_MAX_FALLBACK_ROWS]
    if len(non_empty_rows) > _EXCEL_MAX_FALLBACK_ROWS:
        warnings.append(
            f"Sheet '{sheet_name}' unstructured LLM fallback capped at {_EXCEL_MAX_FALLBACK_ROWS} of {len(non_empty_rows)} non-empty rows."
        )

    chunk_prompt = (
        "Extract Modbus register or coil entries (NOT command instructions) from these spreadsheet/CSV rows. "
        "Return JSON with key 'registers' containing objects with keys: "
        "address (int), name (str), description (str|null), data_type (str|null), "
        "size_words (int|null), scale_factor (str|null), unit (str|null), "
        "access_mode ('R'|'W'|'R/W'|null), range (str|null), default_value (str|null), "
        "chapter (str|null), register_type ('holding'|'input'|'coil'|'discrete_input'|null). "
        "If the rows contain no Modbus registers or coils, return {'registers': []}."
    )

    target_models = fallback_models or requested_models or [sheet_name]
    extracted: list[ExtractedRegisterCandidate] = []
    for chunk_start in range(0, len(capped_rows), _EXCEL_CHUNK_SIZE):
        chunk = capped_rows[chunk_start : chunk_start + _EXCEL_CHUNK_SIZE]
        serialized = "\n".join(
            f"row {row_idx + 1}: " + " | ".join(str(c).strip() for c in row if clean_str(c) is not None)
            for row_idx, row in chunk
        )
        try:
            parsed = _post_llm_json(chunk_prompt, serialized[:12000], timeout=30.0)
        except Exception as exc:
            warnings.append(
                f"LLM tabular fallback failed on sheet '{sheet_name}' chunk {chunk_start // _EXCEL_CHUNK_SIZE + 1} of '{source_file}': {exc}"
            )
            break

        chunk_cands: list[ExtractedRegisterCandidate] = []
        for idx, item in enumerate(parsed.get("registers", []), start=1):
            if not isinstance(item, dict):
                continue
            for model_name in target_models:
                cand = _build_llm_register_candidate(
                    item=item,
                    source_file=source_file,
                    source_location=f"{sheet_name}!llm:{chunk_start + idx}",
                    product_model=model_name,
                    section_label=sheet_name,
                    extraction_method="llm_fallback",
                    confidence=0.75,
                )
                if cand is not None:
                    chunk_cands.append(cand)

        if chunk_start == 0 and not chunk_cands:
            break
        extracted.extend(chunk_cands)

    return extracted, warnings


_NON_COMMAND_TEXT_RE = re.compile(
    r"\b(?:reserved|read[- ]?only\s+register|heartbeat\s+counter|serial\s+number|part\s+number|"
    r"week\s+production|year\s+production|start\s+register|map\s+size|map\s+version)\b",
    re.IGNORECASE,
)


def extract_commands_via_llm(
    page_texts: dict[int | str, str],
    source_file: str,
    product_model: str,
) -> tuple[list[ExtractedCommandCandidate], list[str]]:
    """Extract Modbus command/control instructions from PDF pages or unstructured sheets via LLM."""
    settings = get_settings()
    if not settings.llm_fallback_enabled or not settings.llm_api_key or not page_texts:
        return [], []

    system_prompt = (
        "Extract Modbus command instructions from the documentation below. "
        "Include BOTH: (1) explicit Modbus Command Interface / Opcode / Semaphore table entries, AND "
        "(2) actionable write/reset/toggle/control commands in Holding Register or Coil sections "
        "(e.g., reset toggles written to 1, remote control actions, or dynamic/permanent mode write-command triggers). "
        "STRICTLY EXCLUDE RESERVED entries, Read-only telemetry/measurement/identity/status registers, "
        "and passive timing/configuration parameters (e.g., timeout, ramping interval, heartbeat counter). "
        "Return JSON: {'commands': [{'command_number': int|null, 'command_tag': str|null, "
        "'command_name': str, 'display_name': str|null, 'subsystem': str|null, 'register_type': 'holding'|'coil'|null, "
        "'function_code': str|null, 'register_address': int|null, 'no_of_registers': int|null, 'data_type': str|null, "
        "'access_mode': 'W'|'R/W'|null, 'parameters': [str], 'user_notes': str|null, 'description': str|null, "
        "'unprotected_allowed': bool|null}]}. If no real control commands exist, return {'commands': []}."
    )

    def _process_cmd_page(entry: tuple[int | str, str]) -> tuple[list[tuple[ExtractedCommandCandidate, bool]], str | None]:
        page_ref, text = entry
        if not text or not text.strip():
            return [], None
        try:
            parsed = _post_llm_json(system_prompt, text[:12000], timeout=15.0)
        except Exception as exc:
            return [], f"LLM command extraction failed on '{page_ref}' of '{source_file}': {exc}"

        page_cmds: list[tuple[ExtractedCommandCandidate, bool]] = []
        for idx, item in enumerate(parsed.get("commands", []) or [], start=1):
            if not isinstance(item, dict):
                continue
            cmd_name = clean_str(item.get("command_name"))
            if not cmd_name:
                continue
            raw_rtype = clean_str(item.get("register_type"))
            if raw_rtype and raw_rtype.lower() in ("input", "discrete_input", "discrete"):
                continue
            desc = clean_multiline_str(item.get("description"))
            notes = clean_multiline_str(item.get("user_notes"))
            check_blob = f"{cmd_name} {desc or ''} {notes or ''}"
            if _NON_COMMAND_TEXT_RE.search(check_blob):
                continue

            raw_num = item.get("command_number")
            parsed_num, _, _ = parse_address_value(raw_num)
            has_explicit_num = parsed_num is not None
            cmd_num = parsed_num if has_explicit_num else idx
            reg_addr, _, _ = parse_address_value(item.get("register_address"))
            raw_params = item.get("parameters") or []
            params = [clean_str(p) for p in raw_params if clean_str(p)] if isinstance(raw_params, list) else []
            reg_type = raw_rtype.lower() if raw_rtype and raw_rtype.lower() in ("holding", "coil") else None
            acc = normalize_access_mode(item.get("access_mode")) if item.get("access_mode") else None
            page_cmds.append((
                ExtractedCommandCandidate(
                    product_model=product_model,
                    source_file=source_file,
                    source_location=f"{page_ref}:llm_cmd:{idx}",
                    command_number=cmd_num,
                    command_name=cmd_name[:255],
                    display_name=clean_str(item.get("display_name")),
                    command_tag=clean_str(item.get("command_tag")),
                    subsystem=clean_str(item.get("subsystem")),
                    register_type=reg_type,
                    function_code=clean_str(item.get("function_code")),
                    register_address=reg_addr,
                    no_of_registers=item.get("no_of_registers") if isinstance(item.get("no_of_registers"), int) else None,
                    data_type=normalize_data_type(item.get("data_type")) if item.get("data_type") else None,
                    access_mode=acc,
                    description=desc,
                    parameters=params,
                    user_notes=notes,
                    unprotected_allowed=item.get("unprotected_allowed") if isinstance(item.get("unprotected_allowed"), bool) else None,
                ),
                has_explicit_num,
            ))
        return page_cmds, None

    page_entries = list(page_texts.items())[:6]
    collected: list[tuple[ExtractedCommandCandidate, bool]] = []
    warnings: list[str] = []
    if len(page_entries) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(page_entries))) as pool:
            for page_cmds, warn in pool.map(_process_cmd_page, page_entries):
                collected.extend(page_cmds)
                if warn:
                    warnings.append(warn)
    else:
        page_cmds, warn = _process_cmd_page(page_entries[0])
        collected.extend(page_cmds)
        if warn:
            warnings.append(warn)

    used_numbers = {c.command_number for c, explicit in collected if explicit}
    next_seq = 1
    extracted: list[ExtractedCommandCandidate] = []
    for cand, explicit in collected:
        if not explicit:
            while next_seq in used_numbers:
                next_seq += 1
            cand.command_number = next_seq
            used_numbers.add(next_seq)
            next_seq += 1
        extracted.append(cand)

    return extracted, warnings
