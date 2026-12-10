from typing import Any

from app.services.parsers.base import (
    CHECKMARK_FALSY,
    CHECKMARK_TRUTHY,
    ExtractedCommandCandidate,
    ExtractedRegisterCandidate,
    clean_multiline_str,
    clean_str,
    get_support_marker,
    infer_register_type_from_section,
    infer_size_words,
    match_column_field,
    normalize_access_mode,
    normalize_data_type,
    normalize_header,
    parse_address_value,
    parse_bool_flag,
    parse_enum_or_bitmask,
    parse_range_bounds,
    resolve_register_type,
)


def is_table_boundary(row: list[Any], section_hint: str | None = None) -> bool:
    """Return True if row looks like a new table header row."""
    norm_values = {normalize_header(c) for c in row if clean_str(c)}
    if _looks_like_references_header(norm_values):
        return True
    if len(norm_values) < 3:
        return False
    if _looks_like_data_type_ref_header(norm_values):
        return True
    if _looks_like_unit_code_ref_header(norm_values):
        return True
    if _looks_like_command_header(norm_values):
        return True
    fields, _ = map_register_header(row)
    if _looks_like_coil_header(norm_values, fields, section_hint):
        return True
    return "address" in fields and ("description" in fields or "name" in fields)


def slice_table_sample_rows(
    rows: list[list[Any]],
    header_idx: int,
    limit: int = 40,
    section_hint: str | None = None,
) -> list[list[Any]]:
    """Collect data rows immediately following header_idx, stopping before the next table header."""
    sample: list[list[Any]] = []
    for r in rows[header_idx + 1 : header_idx + 1 + limit]:
        if is_table_boundary(r, section_hint=section_hint):
            break
        sample.append(r)
    return sample


def classify_header_row(
    row: list[Any],
    all_rows: list[list[Any]],
    row_idx: int,
    requested_models: list[str],
    section_hint: str | None = None,
) -> tuple[str, dict[str, int], dict[int, str], dict[int, str]] | None:
    """Detect whether a row starts registers, coils, commands, data types, unit codes, or references."""
    norm_cells = {idx: normalize_header(c) for idx, c in enumerate(row) if clean_str(c)}
    norm_values = set(norm_cells.values())

    if _looks_like_references_header(norm_values):
        ref_cols: dict[str, int] = {}
        for idx, n in norm_cells.items():
            if n in ("code", "symbol", "marker", "key"):
                ref_cols.setdefault("code", idx)
            elif n in ("meaning", "description", "interpretation"):
                ref_cols.setdefault("meaning", idx)
        return "references_ref", ref_cols, {}, {}

    if len(norm_cells) < 3:
        return None

    # 1. Data Type Reference Table (Schneider and standard datasheet formats)
    if _looks_like_data_type_ref_header(norm_values):
        ref_cols: dict[str, int] = {}
        for idx, n in norm_cells.items():
            if n == "data type":
                ref_cols["data_type"] = idx
            elif n in ("description", "interpretation", "meaning"):
                ref_cols.setdefault("description", idx)
            elif n in ("native range", "range"):
                ref_cols.setdefault("native_range", idx)
            elif n in ("n/a value", "na value", "invalid value"):
                ref_cols.setdefault("na_value", idx)
            elif n in ("register length", "length registers", "length", "size", "words"):
                ref_cols.setdefault("register_length", idx)
            elif n in ("notes", "user notes", "remarks"):
                ref_cols.setdefault("notes", idx)
        return "data_types_ref", ref_cols, {}, {}

    # 2. Unit Codes Reference Table
    if _looks_like_unit_code_ref_header(norm_values):
        unit_cols: dict[str, int] = {}
        for idx, n in norm_cells.items():
            if n == "code":
                unit_cols["code"] = idx
            elif n in ("abbreviation", "abbr", "symbol", "unit"):
                unit_cols.setdefault("abbreviation", idx)
            elif n in ("description", "meaning", "name"):
                unit_cols.setdefault("description", idx)
        return "unit_codes_ref", unit_cols, {}, {}

    # 3. Command Interface Table
    if _looks_like_command_header(norm_values):
        field_cols: dict[str, int] = {}
        unmapped: dict[int, str] = {}
        for idx, cell in enumerate(row):
            header = clean_str(cell)
            if not header:
                continue
            n = normalize_header(header)
            if n == "subsystem":
                field_cols["subsystem"] = idx
            elif n in ("command name", "command", "action"):
                field_cols.setdefault("command_name", idx)
            elif any(k in n for k in ("command number", "command code", "cmd code", "cmd number", "cmd #", "cmd no", "command id")):
                field_cols.setdefault("command_number", idx)
            elif n in ("command tag", "tag", "mnemonic"):
                field_cols.setdefault("command_tag", idx)
            elif n in ("parameters", "parameter", "parameter / register", "parameter/register", "params", "arguments"):
                field_cols.setdefault("parameters_start", idx)
            elif n in ("user notes", "notes", "expected illustrative result", "expected result", "result", "remarks", "description"):
                field_cols.setdefault("user_notes", idx)
            elif "unprotected" in n:
                field_cols.setdefault("unprotected_allowed", idx)
            else:
                unmapped[idx] = header
        sample_rows = slice_table_sample_rows(all_rows, row_idx, section_hint=section_hint)
        product_cols = detect_product_columns(unmapped, sample_rows, requested_models)
        extra_cols = {idx: hdr for idx, hdr in unmapped.items() if idx not in product_cols}
        return "commands", field_cols, product_cols, extra_cols

    # 4. Coil / Discrete Status Table
    fields, unmapped = map_register_header(row)
    if _looks_like_coil_header(norm_values, fields, section_hint):
        sample_rows = slice_table_sample_rows(all_rows, row_idx, section_hint=section_hint)
        product_cols = detect_product_columns(unmapped, sample_rows, requested_models)
        extra_cols = {idx: hdr for idx, hdr in unmapped.items() if idx not in product_cols}
        return "coils", fields, product_cols, extra_cols

    # 5. Holding / Input / Discrete Register Table
    if "address" in fields and ("description" in fields or "name" in fields):
        if len(fields) >= 3 or any(
            k in fields
            for k in ("data_type", "size_words", "access_mode", "unit", "scale_factor", "register_type")
        ):
            sample_rows = slice_table_sample_rows(all_rows, row_idx, section_hint=section_hint)
            product_cols = detect_product_columns(unmapped, sample_rows, requested_models)
            extra_cols = {idx: hdr for idx, hdr in unmapped.items() if idx not in product_cols}
            return "registers", fields, product_cols, extra_cols

    return None


def map_register_header(row: list[Any]) -> tuple[dict[str, int], dict[int, str]]:
    fields: dict[str, int] = {}
    unmapped: dict[int, str] = {}
    for col_idx, cell in enumerate(row):
        header = clean_str(cell)
        if not header:
            continue
        field_name = match_column_field(header)
        if field_name and field_name not in fields:
            fields[field_name] = col_idx
        else:
            unmapped[col_idx] = header
    return fields, unmapped


def detect_product_columns(
    unmapped: dict[int, str],
    sample_rows: list[list[Any]],
    requested_models: list[str],
) -> dict[int, str]:
    product_cols: dict[int, str] = {}
    requested_norm = {normalize_header(m): m for m in requested_models}

    for col_idx, header_label in unmapped.items():
        norm_label = normalize_header(header_label)
        if norm_label in requested_norm:
            product_cols[col_idx] = requested_norm[norm_label]
            continue

        col_values = [
            normalize_header(r[col_idx])
            for r in sample_rows
            if col_idx < len(r) and r[col_idx] is not None and str(r[col_idx]).strip() != ""
        ]
        if col_values and all(v in CHECKMARK_TRUTHY or v in CHECKMARK_FALSY for v in col_values):
            product_cols[col_idx] = header_label

    return product_cols


def select_product_columns(
    product_cols: dict[int, str],
    requested_models: list[str],
) -> dict[int, str]:
    if not product_cols or not requested_models:
        return product_cols
    req_lookup = {normalize_header(m): m for m in requested_models}
    matched = {
        idx: req_lookup[normalize_header(name)]
        for idx, name in product_cols.items()
        if normalize_header(name) in req_lookup
    }
    return matched if matched else product_cols


def resolve_checked_models(
    row: list[Any],
    product_cols: dict[int, str],
    fallback_models: list[str],
    include_unsupported: bool = False,
) -> list[tuple[str, str | None]]:
    if product_cols:
        if include_unsupported:
            has_any_model_cell = any(
                col_idx < len(row) and row[col_idx] is not None and str(row[col_idx]).strip() != ""
                for col_idx in product_cols
            )
            if not has_any_model_cell:
                return []
            entries: list[tuple[str, str | None]] = []
            for col_idx, model_name in product_cols.items():
                raw_cell = row[col_idx] if col_idx < len(row) else None
                marker = get_support_marker(raw_cell)
                entries.append((model_name, marker if marker is not None else "NOT_SUPPORTED"))
            return entries

        checked: list[tuple[str, str | None]] = []
        for col_idx, model_name in product_cols.items():
            if col_idx < len(row):
                marker = get_support_marker(row[col_idx])
                if marker is not None:
                    checked.append((model_name, marker))
        return checked
    return [(m, None) for m in fallback_models]


def extract_extra_fields(row: list[Any], extra_cols: dict[int, str] | None) -> dict[str, Any]:
    """Capture any non-empty vendor-specific extra columns using their original header labels."""
    if not extra_cols:
        return {}
    extras: dict[str, Any] = {}
    for col_idx, header_label in extra_cols.items():
        if col_idx < len(row):
            val = clean_multiline_str(row[col_idx])
            if val is not None:
                extras[header_label] = val
    return extras


def parse_register_row(
    row: list[Any],
    source_file: str,
    source_location: str,
    section_label: str,
    field_cols: dict[str, int],
    product_cols: dict[int, str],
    fallback_models: list[str],
    cur_cat: str | None = None,
    cur_sub1: str | None = None,
    cur_sub2: str | None = None,
    extra_cols: dict[int, str] | None = None,
    extraction_method: str = "excel_table",
    confidence: float = 1.0,
) -> tuple[list[ExtractedRegisterCandidate], str | None, str | None, str | None]:
    def get_raw(key: str) -> Any:
        idx = field_cols.get(key)
        return row[idx] if idx is not None and idx < len(row) else None

    cat_val = clean_str(get_raw("chapter"))
    sub1_val = clean_str(get_raw("sub_cat_1"))
    sub2_val = clean_str(get_raw("sub_cat_2"))
    if cat_val:
        cur_cat = cat_val
        cur_sub1 = sub1_val
        cur_sub2 = sub2_val
    elif sub1_val:
        cur_sub1 = sub1_val
        cur_sub2 = sub2_val
    elif sub2_val:
        cur_sub2 = sub2_val

    has_user_notes = "user_notes" in field_cols
    raw_name = clean_str(get_raw("name"))
    raw_desc_col = clean_str(get_raw("description"))
    raw_notes = clean_multiline_str(get_raw("user_notes"))

    if has_user_notes:
        reg_name = raw_name or raw_desc_col
        reg_desc = raw_notes
    else:
        reg_name = raw_name or raw_desc_col
        desc_text = clean_multiline_str(get_raw("description"))
        reg_desc = desc_text if desc_text and desc_text != reg_name else None

    data_type = normalize_data_type(get_raw("data_type"))
    size_words = infer_size_words(data_type, get_raw("size_words"))
    access_mode = normalize_access_mode(get_raw("access_mode"))

    if not reg_name:
        if data_type is None and size_words is None:
            return [], cur_cat, cur_sub1, cur_sub2
        reg_name = sub2_val or sub1_val or cat_val
        if not reg_name:
            return [], cur_cat, cur_sub1, cur_sub2

    address, address_end, inferred_type = parse_address_value(get_raw("address"))
    if address is None:
        return [], cur_cat, cur_sub1, cur_sub2

    checked = resolve_checked_models(row, product_cols, fallback_models, include_unsupported=True)
    if not checked:
        return [], cur_cat, cur_sub1, cur_sub2

    explicit_end, _, _ = parse_address_value(get_raw("address_end"))
    if explicit_end is not None:
        address_end = explicit_end

    range_min, range_max, range_raw = parse_range_bounds(get_raw("range_raw"))
    if clean_str(get_raw("range_min")):
        range_min = clean_str(get_raw("range_min"))
    if clean_str(get_raw("range_max")):
        range_max = clean_str(get_raw("range_max"))

    enum_or_bitmask = parse_enum_or_bitmask(reg_desc, range_raw)
    chapter_parts = [p for p in (cur_cat, cur_sub1, cur_sub2) if p]
    chapter = " > ".join(chapter_parts) if chapter_parts else section_label
    reg_type = resolve_register_type(
        address=address,
        explicit_type=clean_str(get_raw("register_type")),
        inferred_from_address=inferred_type,
        section_text=chapter or section_label,
    )

    extra_fields = extract_extra_fields(row, extra_cols)
    results: list[ExtractedRegisterCandidate] = []
    for model_name, marker in checked:
        results.append(
            ExtractedRegisterCandidate(
                product_model=model_name,
                source_file=source_file,
                source_location=source_location,
                support_marker=marker,
                address=address,
                address_end=address_end,
                register_type=reg_type,
                function_code=clean_str(get_raw("function_code")),
                name=reg_name[:255],
                description=reg_desc,
                data_type=data_type,
                size_words=size_words,
                scale_factor=clean_str(get_raw("scale_factor")),
                unit=clean_str(get_raw("unit")),
                access_mode=access_mode,
                chapter=chapter[:255] if chapter else None,
                default_value=clean_multiline_str(get_raw("default_value")),
                range_min=range_min,
                range_max=range_max,
                range_raw=range_raw,
                non_volatile=parse_bool_flag(get_raw("non_volatile")),
                enum_or_bitmask=enum_or_bitmask,
                extra_fields=dict(extra_fields),
                extraction_method=extraction_method,
                confidence=confidence,
            )
        )
    return results, cur_cat, cur_sub1, cur_sub2


def parse_coil_row(
    row: list[Any],
    source_file: str,
    source_location: str,
    section_label: str,
    field_cols: dict[str, int],
    product_cols: dict[int, str],
    fallback_models: list[str],
    cur_cat: str | None = None,
    cur_sub1: str | None = None,
    cur_sub2: str | None = None,
    extra_cols: dict[int, str] | None = None,
    extraction_method: str = "excel_coil_table",
    confidence: float = 1.0,
) -> tuple[list[ExtractedRegisterCandidate], str | None, str | None, str | None]:
    def get_raw(key: str) -> Any:
        idx = field_cols.get(key)
        return row[idx] if idx is not None and idx < len(row) else None

    cat_val = clean_str(get_raw("chapter"))
    sub1_val = clean_str(get_raw("sub_cat_1"))
    sub2_val = clean_str(get_raw("sub_cat_2"))
    if cat_val:
        cur_cat = cat_val
        cur_sub1 = sub1_val
        cur_sub2 = sub2_val
    elif sub1_val:
        cur_sub1 = sub1_val
        cur_sub2 = sub2_val
    elif sub2_val:
        cur_sub2 = sub2_val

    addr_raw = get_raw("coil_address")
    if addr_raw is None:
        addr_raw = get_raw("address")
    coil_addr, _, _ = parse_address_value(addr_raw)

    raw_name = clean_str(get_raw("name"))
    raw_desc = clean_str(get_raw("description"))
    name = raw_name or raw_desc
    if coil_addr is None or not name:
        return [], cur_cat, cur_sub1, cur_sub2

    checked = resolve_checked_models(row, product_cols, fallback_models, include_unsupported=True)
    if not checked:
        return [], cur_cat, cur_sub1, cur_sub2

    ref_reg, _, _ = parse_address_value(get_raw("reference_register"))
    bit_pos, _, _ = parse_address_value(get_raw("bit_position"))
    publish_flag = clean_str(get_raw("publish"))
    raw_notes = clean_multiline_str(get_raw("user_notes"))
    chapter_parts = [p for p in (cur_cat, cur_sub1, cur_sub2) if p]
    chapter = " > ".join(chapter_parts) if chapter_parts else section_label

    desc_bits = []
    if ref_reg is not None:
        desc_bits.append(f"Ref Register {ref_reg}")
    if bit_pos is not None:
        desc_bits.append(f"Bit {bit_pos}")
    if publish_flag:
        desc_bits.append(f"Publish={publish_flag}")
    if desc_bits:
        description = ", ".join(desc_bits)
        if raw_notes:
            description = f"{description}; {raw_notes}"
    elif raw_notes:
        description = raw_notes
    else:
        description = raw_desc if raw_desc and raw_desc != name else None

    range_min, range_max, range_raw = parse_range_bounds(get_raw("range_raw"))
    access_mode = normalize_access_mode(get_raw("access_mode")) or "R"

    extra_fields = extract_extra_fields(row, extra_cols)
    if publish_flag:
        extra_fields.setdefault("Publish", publish_flag)

    results: list[ExtractedRegisterCandidate] = []
    for model_name, marker in checked:
        results.append(
            ExtractedRegisterCandidate(
                product_model=model_name,
                source_file=source_file,
                source_location=source_location,
                support_marker=marker,
                address=coil_addr,
                register_type="coil",
                function_code=clean_str(get_raw("function_code")) or "01/02",
                name=name[:255],
                description=description,
                data_type=normalize_data_type(get_raw("data_type")) or "BOOLEAN",
                size_words=1,
                access_mode=access_mode,
                chapter=chapter[:255] if chapter else None,
                range_min=range_min,
                range_max=range_max,
                range_raw=range_raw,
                reference_register=ref_reg,
                bit_position=bit_pos,
                extra_fields=dict(extra_fields),
                extraction_method=extraction_method,
                confidence=confidence,
            )
        )
    return results, cur_cat, cur_sub1, cur_sub2


def parse_command_row(
    row: list[Any],
    source_file: str,
    source_location: str,
    field_cols: dict[str, int],
    product_cols: dict[int, str],
    fallback_models: list[str],
    cur_subsystem: str | None,
    default_subsystem: str | None = None,
    extra_cols: dict[int, str] | None = None,
) -> tuple[list[ExtractedCommandCandidate], str | None]:
    def get_raw(key: str) -> Any:
        idx = field_cols.get(key)
        return row[idx] if idx is not None and idx < len(row) else None

    subsys = clean_str(get_raw("subsystem"))
    if subsys:
        cur_subsystem = subsys

    cmd_name = clean_str(get_raw("command_name"))
    cmd_num, _, _ = parse_address_value(get_raw("command_number"))
    if not cmd_name or cmd_num is None:
        return [], cur_subsystem

    checked = resolve_checked_models(row, product_cols, fallback_models)
    if not checked:
        return [], cur_subsystem

    params: list[str] = []
    p_start = field_cols.get("parameters_start")
    notes_idx = field_cols.get("user_notes")
    unprot_idx = field_cols.get("unprotected_allowed")
    extra_after_params = [idx for idx in (extra_cols or {}) if p_start is not None and idx > p_start]
    p_end = min(
        [idx for idx in (notes_idx, unprot_idx, *extra_after_params, len(row)) if idx is not None],
        default=len(row),
    )
    if p_start is not None and p_start < p_end:
        for col_idx in range(p_start, p_end):
            cell_text = clean_multiline_str(row[col_idx])
            if cell_text:
                params.extend(ln.strip() for ln in cell_text.splitlines() if ln.strip())

    cmd_tag = clean_str(get_raw("command_tag"))
    user_notes = clean_multiline_str(get_raw("user_notes"))
    unprotected = parse_bool_flag(get_raw("unprotected_allowed"))
    effective_subsystem = cur_subsystem or default_subsystem
    extra_fields = extract_extra_fields(row, extra_cols)

    results: list[ExtractedCommandCandidate] = []
    for model_name, marker in checked:
        results.append(
            ExtractedCommandCandidate(
                product_model=model_name,
                source_file=source_file,
                source_location=source_location,
                support_marker=marker,
                command_number=cmd_num,
                command_tag=cmd_tag,
                command_name=cmd_name[:255],
                subsystem=effective_subsystem,
                parameters=params,
                user_notes=user_notes,
                unprotected_allowed=unprotected,
                extra_fields=dict(extra_fields),
            )
        )
    return results, cur_subsystem


def parse_data_type_ref_row(
    row: list[Any],
    field_cols: dict[str, int] | None = None,
) -> dict[str, Any] | None:
    if field_cols:
        def _col(k: str) -> str | None:
            idx = field_cols.get(k)
            return clean_multiline_str(row[idx]) if idx is not None and idx < len(row) else None

        dt_val = _col("data_type")
        if not dt_val or normalize_header(dt_val) in ("alarm attributes", "code", "data type"):
            return None
        entry: dict[str, Any] = {
            "data_type": dt_val,
            "description": _col("description"),
            "native_range": _col("native_range"),
            "na_value": _col("na_value"),
            "notes": _col("notes"),
        }
        reg_len = clean_str(row[field_cols["register_length"]]) if "register_length" in field_cols and field_cols["register_length"] < len(row) else None
        if reg_len is not None:
            entry["register_length"] = reg_len
        return entry

    cols = [clean_multiline_str(c) for c in row[:5]]
    if not cols or not cols[0]:
        return None
    if normalize_header(cols[0]) in ("alarm attributes", "code"):
        return None
    return {
        "data_type": cols[0],
        "description": cols[1] if len(cols) > 1 else None,
        "native_range": cols[2] if len(cols) > 2 else None,
        "na_value": cols[3] if len(cols) > 3 else None,
        "notes": cols[4] if len(cols) > 4 else None,
    }


def parse_unit_code_ref_row(
    row: list[Any],
    field_cols: dict[str, int] | None = None,
) -> dict[str, Any] | None:
    if field_cols and "code" in field_cols:
        c_idx = field_cols["code"]
        a_idx = field_cols.get("abbreviation")
        d_idx = field_cols.get("description")
        raw_code = clean_str(row[c_idx]) if c_idx < len(row) else None
        abbr = clean_str(row[a_idx]) if a_idx is not None and a_idx < len(row) else None
        desc = clean_str(row[d_idx]) if d_idx is not None and d_idx < len(row) else None
    else:
        cols = [clean_str(c) for c in row[:3]]
        raw_code = cols[0] if len(cols) > 0 else None
        abbr = cols[1] if len(cols) > 1 else None
        desc = cols[2] if len(cols) > 2 else None

    if raw_code is None:
        return None
    code_num, _, _ = parse_address_value(raw_code)
    if code_num is None:
        return None
    return {
        "code": code_num,
        "abbreviation": abbr,
        "description": desc,
    }


def parse_reference_key_meaning_row(
    row: list[Any],
    field_cols: dict[str, int] | None = None,
) -> dict[str, Any] | None:
    c_idx = field_cols.get("code", 0) if field_cols else 0
    m_idx = field_cols.get("meaning", 1) if field_cols else 1
    raw_code = str(row[c_idx]).strip() if c_idx < len(row) and row[c_idx] is not None else ""
    meaning = clean_multiline_str(row[m_idx]) if m_idx < len(row) else None
    if not raw_code or not meaning:
        return None
    if normalize_header(raw_code) == "code":
        return None
    return {"code": raw_code, "meaning": meaning}


def _looks_like_references_header(norm_values: set[str]) -> bool:
    return len(norm_values) == 2 and (
        "meaning" in norm_values and any(k in norm_values for k in ("code", "symbol", "marker", "key"))
    )


def _looks_like_data_type_ref_header(norm_values: set[str]) -> bool:
    if "data type" not in norm_values:
        return False
    if any(k in norm_values for k in ("address", "register", "register number", "reg addr", "register address")):
        return False
    return any(
        k in norm_values
        for k in ("native range", "n/a value", "interpretation", "register length", "length registers")
    )


def _looks_like_unit_code_ref_header(norm_values: set[str]) -> bool:
    return (
        "code" in norm_values
        and any(k in norm_values for k in ("abbreviation", "abbr", "symbol"))
        and any(k in norm_values for k in ("description", "meaning", "name"))
    )


def _looks_like_command_header(norm_values: set[str]) -> bool:
    has_cmd_name = any(k in norm_values for k in ("command name", "command", "action"))
    has_cmd_num_or_tag = any(
        any(tok in v for tok in ("command number", "command code", "cmd code", "cmd number", "cmd #", "cmd no", "command id"))
        or v in ("command tag",)
        for v in norm_values
    )
    return has_cmd_name and has_cmd_num_or_tag


def _looks_like_coil_header(
    norm_values: set[str],
    fields: dict[str, int],
    section_hint: str | None,
) -> bool:
    has_coil = any(v in ("coil", "coil address", "coil addr") for v in norm_values)
    has_label = "name" in fields or "description" in fields
    if has_coil and has_label:
        return True
    if section_hint and infer_register_type_from_section(section_hint) == "coil":
        return ("address" in fields or "coil_address" in fields) and has_label
    return False
