from pathlib import Path
import re
from typing import Any

import pdfplumber
import pymupdf

from app.services.parsers.base import (
    ExtractedCommandCandidate,
    ExtractedRegisterCandidate,
    clean_str,
    parse_address_value,
)
from app.services.parsers.tabular import (
    classify_header_row,
    parse_coil_row,
    parse_command_row,
    parse_data_type_ref_row,
    parse_reference_key_meaning_row,
    parse_register_row,
    parse_unit_code_ref_row,
    select_product_columns,
)


def parse_pdf_file(
    file_path: Path,
    product_model: str,
    requested_models: list[str] | None = None,
) -> tuple[
    list[ExtractedRegisterCandidate],
    list[ExtractedCommandCandidate],
    dict[str, list[dict[str, Any]]],
    list[str],
    list[int],
    list[str],
]:
    """
    Extract Modbus register, coil, command, and reference tables from single-product or multi-model PDFs.

    Returns:
        (registers, commands, reference_tables, detected_models, low_confidence_pages, warnings)
    """
    requested = [m.strip() for m in (requested_models or []) if m.strip()]
    fallback_models = [product_model]

    registers: list[ExtractedRegisterCandidate] = []
    commands: list[ExtractedCommandCandidate] = []
    reference_tables: dict[str, list[dict[str, Any]]] = {}
    detected_models: list[str] = []
    low_confidence_pages: list[int] = []
    warnings: list[str] = []

    current_chapter: str | None = None
    active_section_area: str | None = None
    active_mode: str | None = None
    active_field_cols: dict[str, int] | None = None
    active_product_cols: dict[int, str] = {}
    active_extra_cols: dict[int, str] = {}
    cur_cat: str | None = None
    cur_sub1: str | None = None
    cur_sub2: str | None = None
    cur_subsystem: str | None = None

    doc = pymupdf.open(str(file_path))
    try:
        page_texts = [doc[i].get_text("text") for i in range(len(doc))]
        page_lines = [_extract_page_lines_with_y(doc[i]) for i in range(len(doc))]

        with pdfplumber.open(str(file_path)) as pdf:
            for page_num, page in enumerate(pdf.pages, start=1):
                page_text = page_texts[page_num - 1] if page_num - 1 < len(page_texts) else ""
                lines_on_page = page_lines[page_num - 1] if page_num - 1 < len(page_lines) else []
                pymupdf_page = doc[page_num - 1] if page_num - 1 < len(doc) else None

                extracted_tables = _extract_page_tables_with_fallback(page, page_text, pymupdf_page=pymupdf_page)
                if extracted_tables and extracted_tables[0][0] is not None:
                    first_table_top = float(extracted_tables[0][0][1])
                    top_lines = [text for _, y1, text in lines_on_page if y1 <= first_table_top + 4]
                else:
                    top_lines = [text for _, _, text in lines_on_page[:12]]
                top_heading = _detect_section_heading_from_lines(top_lines)
                if top_heading:
                    current_chapter = top_heading
                    heading_area = _infer_area_from_heading(top_heading)
                    if heading_area is not None:
                        active_section_area = heading_area
                page_had_structured_data = False
                prev_table_bottom = 0.0

                for table_idx, (table_bbox, raw_table) in enumerate(extracted_tables):
                    cleaned_rows = [
                        [cell.strip() if isinstance(cell, str) else cell for cell in row]
                        for row in raw_table
                        if row and any(cell is not None and str(cell).strip() for cell in row)
                    ]
                    if not cleaned_rows:
                        continue

                    table_top = float(table_bbox[1]) if table_bbox else prev_table_bottom
                    table_bottom = float(table_bbox[3]) if table_bbox else prev_table_bottom
                    above_lines = [
                        text
                        for y0, y1, text in lines_on_page
                        if prev_table_bottom - 4 <= y0 and y1 <= table_top + 6
                    ]
                    table_heading = _detect_section_heading_from_lines(above_lines)
                    if table_heading:
                        current_chapter = table_heading
                        heading_area = _infer_area_from_heading(table_heading)
                        if heading_area is not None:
                            active_section_area = heading_area
                    prev_table_bottom = max(prev_table_bottom, table_bottom)

                    section_label = current_chapter or f"Page {page_num}"
                    type_hint_section = section_label
                    if active_section_area and _infer_area_from_heading(section_label) is None:
                        type_hint_section = f"{active_section_area} register :: {section_label}"
                    prev_mode = active_mode
                    header_match = _find_table_header_with_mode(
                        rows=cleaned_rows,
                        requested_models=requested,
                        section_hint=type_hint_section,
                    )

                    if header_match is not None:
                        header_idx, mode, field_cols, product_cols, active_extra_cols = header_match
                        active_mode = mode
                        active_field_cols = field_cols
                        active_product_cols = select_product_columns(product_cols, requested)
                        for m_name in active_product_cols.values():
                            if m_name not in detected_models:
                                detected_models.append(m_name)
                        is_continued = mode == prev_mode and "continued" in section_label.lower()
                        if not is_continued:
                            cur_cat = cur_sub1 = cur_sub2 = cur_subsystem = None
                        data_rows = cleaned_rows[header_idx + 1 :]
                    elif (
                        active_mode
                        and active_field_cols
                        and _looks_like_continuation_row(cleaned_rows[0], active_mode, active_field_cols)
                    ):
                        mode = active_mode
                        field_cols = active_field_cols
                        product_cols = active_product_cols
                        data_rows = cleaned_rows
                    else:
                        # Non-Modbus summary/comms tables reset previous continuation context if unrelated
                        continue

                    effective_fallback = detected_models if detected_models else fallback_models
                    effective_product_cols = (
                        select_product_columns(product_cols, requested) if header_match is not None else active_product_cols
                    )

                    for row_offset, row in enumerate(data_rows, start=1):
                        # Check mid-table header transitions cleanly
                        if header_match is not None or active_mode:
                            nested = classify_header_row(
                                row=row,
                                all_rows=data_rows,
                                row_idx=row_offset - 1,
                                requested_models=requested,
                                section_hint=section_label,
                            )
                            if nested is not None:
                                mode, field_cols, nested_pcols, active_extra_cols = nested
                                active_mode = mode
                                active_field_cols = field_cols
                                active_product_cols = select_product_columns(nested_pcols, requested)
                                effective_product_cols = active_product_cols
                                for m_name in active_product_cols.values():
                                    if m_name not in detected_models:
                                        detected_models.append(m_name)
                                cur_cat = cur_sub1 = cur_sub2 = cur_subsystem = None
                                continue

                        loc = f"page:{page_num}:table:{table_idx + 1}:row:{row_offset}"

                        if mode == "registers":
                            reg_items, cur_cat, cur_sub1, cur_sub2 = parse_register_row(
                                row=row,
                                source_file=file_path.name,
                                source_location=loc,
                                section_label=type_hint_section,
                                field_cols=field_cols,
                                product_cols=effective_product_cols,
                                fallback_models=effective_fallback,
                                cur_cat=cur_cat,
                                cur_sub1=cur_sub1,
                                cur_sub2=cur_sub2,
                                extra_cols=active_extra_cols,
                                extraction_method="pdf_table",
                                confidence=0.95,
                            )
                            if reg_items:
                                if section_label and type_hint_section != section_label:
                                    for item in reg_items:
                                        if item.chapter == type_hint_section:
                                            item.chapter = section_label
                                registers.extend(reg_items)
                                page_had_structured_data = True

                        elif mode == "coils":
                            coil_items, cur_cat, cur_sub1, cur_sub2 = parse_coil_row(
                                row=row,
                                source_file=file_path.name,
                                source_location=loc,
                                section_label=section_label,
                                field_cols=field_cols,
                                product_cols=effective_product_cols,
                                fallback_models=effective_fallback,
                                cur_cat=cur_cat,
                                cur_sub1=cur_sub1,
                                cur_sub2=cur_sub2,
                                extra_cols=active_extra_cols,
                                extraction_method="pdf_table",
                                confidence=0.95,
                            )
                            if coil_items:
                                registers.extend(coil_items)
                                page_had_structured_data = True

                        elif mode == "commands":
                            cmd_items, cur_subsystem = parse_command_row(
                                row=row,
                                source_file=file_path.name,
                                source_location=loc,
                                field_cols=field_cols,
                                product_cols=effective_product_cols,
                                fallback_models=effective_fallback,
                                cur_subsystem=cur_subsystem,
                                default_subsystem=section_label,
                                extra_cols=active_extra_cols,
                            )
                            if cmd_items:
                                commands.extend(cmd_items)
                                page_had_structured_data = True

                        elif mode == "data_types_ref":
                            entry = parse_data_type_ref_row(row, field_cols)
                            if entry:
                                reference_tables.setdefault("data_types", []).append(entry)
                                page_had_structured_data = True

                        elif mode == "unit_codes_ref":
                            entry = parse_unit_code_ref_row(row, field_cols)
                            if entry:
                                reference_tables.setdefault("unit_codes", []).append(entry)
                                page_had_structured_data = True

                        elif mode == "references_ref":
                            entry = parse_reference_key_meaning_row(row, field_cols)
                            if entry:
                                reference_tables.setdefault("references", []).append(entry)
                                page_had_structured_data = True

                if not page_had_structured_data and _page_looks_like_register_text(page_text):
                    low_confidence_pages.append(page_num)
    finally:
        doc.close()

    if not detected_models and (registers or commands):
        detected_models = list(dict.fromkeys(r.product_model for r in registers) or dict.fromkeys(c.product_model for c in commands))

    if low_confidence_pages:
        warnings.append(
            f"PDF '{file_path.name}' had unstructured register-like text on pages {low_confidence_pages}."
        )

    return registers, commands, reference_tables, detected_models, low_confidence_pages, warnings


def extract_pdf_pages_text(file_path: Path, page_numbers: list[int]) -> dict[int, str]:
    """Return raw text for requested 1-based page numbers (used by optional LLM fallback)."""
    result: dict[int, str] = {}
    doc = pymupdf.open(str(file_path))
    try:
        for page_num in page_numbers:
            if 1 <= page_num <= len(doc):
                result[page_num] = doc[page_num - 1].get_text("text")
    finally:
        doc.close()
    return result


def extract_pdf_command_pages_text(file_path: Path, max_pages: int = 6) -> dict[int, str]:
    """Return raw text for PDF pages containing command tables or control/write command actions."""
    explicit_cmd_markers = (
        "command interface",
        "command table",
        "command list",
        "command block",
        "command number",
        "command code",
        "command tag",
        "cmd code",
        "cmd number",
        "control block",
        "semaphore",
    )
    actionable_cmd_markers = (
        "control word",
        "remote control",
        "write command",
        "write commands",
        "execute command",
        "toggle bit",
        "written to 1",
        "reset active power",
        "reset reactive power",
        "reset pf",
        "function code 05",
        "function code 06",
        "function code 16",
    )
    excluded_section_markers = (
        "table of contents",
        "document revisions",
        "5.2 input registers",
        "5.2.1",
        "5.2.2",
        "5.2.3",
    )
    scored: list[tuple[int, int, str]] = []
    doc = pymupdf.open(str(file_path))
    try:
        for idx in range(len(doc)):
            txt = doc[idx].get_text("text")
            low = re.sub(r"\s+", " ", txt.lower())
            if any(m in low for m in excluded_section_markers) and not any(
                kw in low for kw in (*explicit_cmd_markers, "toggle bit", "written to 1")
            ):
                continue
            explicit_hits = sum(1 for kw in explicit_cmd_markers if kw in low)
            action_hits = sum(1 for kw in actionable_cmd_markers if kw in low)
            if explicit_hits > 0 or action_hits > 0:
                score = explicit_hits * 10 + action_hits
                scored.append((score, idx + 1, txt))
    finally:
        doc.close()

    scored.sort(key=lambda item: (-item[0], item[1]))
    top_pages = sorted(scored[:max_pages], key=lambda item: item[1])
    return {page_num: txt for _, page_num, txt in top_pages}


def _extract_page_lines_with_y(page: pymupdf.Page) -> list[tuple[float, float, str]]:
    lines: list[tuple[float, float, str]] = []
    data = page.get_text("dict")
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", []):
            spans = ln.get("spans", [])
            text = "".join(s.get("text", "") for s in spans).strip()
            if text:
                bbox = ln.get("bbox", (0, 0, 0, 0))
                lines.append((float(bbox[1]), float(bbox[3]), text))
    lines.sort(key=lambda item: item[0])
    return lines


def _coalesce_pymupdf_table(table: Any) -> list[list[str | None]]:
    """Collapse fragmented vertical/sub-column table cells using row cell x-intervals."""
    raw_rows = table.extract() or []
    if not raw_rows or not getattr(table, "rows", None):
        return raw_rows

    row_cells = [r.cells for r in table.rows]
    col_intervals: list[tuple[float, float]] = []
    best_score = (-1, -1.0)
    for ri in range(1, len(raw_rows)):
        cells_ri = row_cells[ri] if ri < len(row_cells) else []
        txt_ri = raw_rows[ri]
        spans = [
            (float(rect[0]), float(rect[2]))
            for ci, rect in enumerate(cells_ri)
            if rect is not None and ci < len(txt_ri) and (txt_ri[ci] or "").strip()
        ]
        if len(spans) >= 3:
            spans.sort(key=lambda iv: iv[0])
            cov = sum(iv[1] - iv[0] for iv in spans)
            score = (len(spans), cov)
            if score > best_score:
                best_score = score
                col_intervals = spans

    if len(col_intervals) < 3:
        return raw_rows

    bbox = tuple(float(v) for v in table.bbox)
    closed_cols: list[tuple[float, float]] = []
    prev_x1 = bbox[0]
    for x0, x1 in col_intervals:
        if x0 - prev_x1 >= 18.0:
            closed_cols.append((prev_x1, x0))
        closed_cols.append((x0, x1))
        prev_x1 = max(prev_x1, x1)
    if bbox[2] - prev_x1 >= 15.0:
        closed_cols.append((prev_x1, bbox[2]))

    projected: list[list[str | None]] = []
    num_cols = len(closed_cols)
    for ri, raw_row in enumerate(raw_rows):
        cells_ri = row_cells[ri] if ri < len(row_cells) else []
        buckets: list[list[tuple[float, str]]] = [[] for _ in range(num_cols)]
        for ci, val in enumerate(raw_row):
            text = (val or "").strip() if isinstance(val, str) else (str(val).strip() if val is not None else "")
            if not text:
                continue
            rect = cells_ri[ci] if ci < len(cells_ri) else None
            if rect is None:
                continue
            cx = 0.5 * (float(rect[0]) + float(rect[2]))
            target_idx = None
            for k, (cx0, cx1) in enumerate(closed_cols):
                if cx0 - 2.0 <= cx <= cx1 + 2.0:
                    target_idx = k
                    break
            if target_idx is None:
                target_idx = min(
                    range(num_cols),
                    key=lambda k: max(0.0, closed_cols[k][0] - cx, cx - closed_cols[k][1]),
                )
            buckets[target_idx].append((float(rect[0]), text))

        out_row: list[str | None] = []
        for frags in buckets:
            if not frags:
                out_row.append(None)
            else:
                frags.sort(key=lambda item: item[0])
                out_row.append(" ".join(t for _, t in frags))
        projected.append(out_row)
    return projected


def _extract_pymupdf_tables(
    pymupdf_page: pymupdf.Page,
) -> list[tuple[tuple[float, float, float, float] | None, list[list[Any]]]]:
    try:
        found = pymupdf_page.find_tables()
    except Exception:
        return []
    out: list[tuple[tuple[float, float, float, float] | None, list[list[Any]]]] = []
    for tbl in getattr(found, "tables", None) or []:
        rows = _coalesce_pymupdf_table(tbl)
        if rows:
            out.append((tuple(float(v) for v in tbl.bbox), rows))
    return out


def _extract_page_tables_with_fallback(
    page: pdfplumber.page.Page,
    page_text: str,
    pymupdf_page: pymupdf.Page | None = None,
) -> list[tuple[tuple[float, float, float, float] | None, list[list[Any]]]]:
    tables = page.find_tables() or []
    results = [(t.bbox, t.extract()) for t in tables if t.extract()]
    if _tables_have_recognizable_modbus_header(results, page_text):
        return results

    if pymupdf_page is not None:
        mupdf_results = _extract_pymupdf_tables(pymupdf_page)
        if _tables_have_recognizable_modbus_header(mupdf_results, page_text):
            return mupdf_results

    if not _page_looks_like_register_text(page_text):
        return results

    for settings in (
        {"vertical_strategy": "text", "horizontal_strategy": "lines"},
        {"vertical_strategy": "text", "horizontal_strategy": "text"},
    ):
        alt_tables = page.find_tables(table_settings=settings) or []
        alt_results = [(t.bbox, t.extract()) for t in alt_tables if t.extract()]
        if _tables_have_recognizable_modbus_header(alt_results, page_text):
            return alt_results

    return results


def _tables_have_recognizable_modbus_header(
    tables: list[tuple[tuple[float, float, float, float] | None, list[list[Any]]]],
    page_text: str,
) -> bool:
    if not tables:
        return False
    for _, raw in tables:
        cleaned = [[clean_str(c) for c in row] for row in raw if row and any(clean_str(c) for c in row)]
        if not cleaned:
            continue
        if _find_table_header_with_mode(cleaned, [], page_text) is not None:
            return True
    return False


def _find_table_header_with_mode(
    rows: list[list[str | None]],
    requested_models: list[str],
    section_hint: str | None,
) -> tuple[int, str, dict[str, int], dict[int, str], dict[int, str]] | None:
    for idx in range(min(len(rows), 5)):
        detected = classify_header_row(
            row=rows[idx],
            all_rows=rows,
            row_idx=idx,
            requested_models=requested_models,
            section_hint=section_hint,
        )
        if detected is not None:
            mode, field_cols, product_cols, extra_cols = detected
            return idx, mode, field_cols, product_cols, extra_cols
    return None


def _looks_like_continuation_row(
    row: list[str | None],
    mode: str,
    field_cols: dict[str, int],
) -> bool:
    if mode in ("registers", "coils"):
        addr_idx = field_cols.get("coil_address") if mode == "coils" else None
        if addr_idx is None:
            addr_idx = field_cols.get("address")
        if addr_idx is None or addr_idx >= len(row):
            return False
        addr, _, _ = parse_address_value(row[addr_idx])
        return addr is not None
    if mode == "commands":
        cmd_idx = field_cols.get("command_number")
        if cmd_idx is None or cmd_idx >= len(row):
            return False
        cmd_num, _, _ = parse_address_value(row[cmd_idx])
        return cmd_num is not None
    return False


def _infer_area_from_heading(heading: str | None) -> str | None:
    if not heading:
        return None
    low = heading.lower()
    if "coil" in low:
        return "coil"
    if "discrete input" in low or "discrete status" in low:
        return "discrete_input"
    if "input register" in low:
        return "input"
    if "holding register" in low:
        return "holding"
    return None


def _detect_section_heading_from_lines(lines: list[str]) -> str | None:
    # Prefer the closest (bottom-most) matching heading directly above a table
    for line in reversed(lines):
        stripped = line.strip()
        if not stripped or len(stripped) < 4 or len(stripped) > 120:
            continue
        if re.search(r"\.{3,}\s*\d+\s*$", stripped):
            continue
        if re.match(
            r"^(?:(?:chapter|section)\s+\d+(?:\.\d+)?|\d+(?:\.\d+)?)\s*[:.\-]?\s+[A-Za-z].{3,100}$",
            stripped,
            re.IGNORECASE,
        ):
            return stripped[:150]
        if re.search(
            r"\b(?:input\s+register|holding\s+register|coil|discrete\s+status|discrete\s+input|command\s+interface|data\s+type|unit\s+code)\b",
            stripped,
            re.IGNORECASE,
        ) and not stripped.endswith("."):
            return stripped[:150]
    return None


def _page_looks_like_register_text(page_text: str) -> bool:
    if not page_text:
        return False
    lower = page_text.lower()
    has_keywords = any(
        k in lower
        for k in (
            "register",
            "modbus",
            "float32",
            "uint16",
            "int16",
            "unsigned integer",
            "signed integer",
            "holding",
            "coil",
            "command",
        )
    )
    addr_hits = len(re.findall(r"\b(?:0\d{3}|[134]\d{4,5}|0x[0-9a-f]{3,4})\b", lower))
    return has_keywords and addr_hits >= 2
