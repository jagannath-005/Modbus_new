import csv
from pathlib import Path
from typing import Any

import openpyxl
import xlrd

from app.services.parsers.base import (
    ExtractedCommandCandidate,
    ExtractedRegisterCandidate,
    normalize_header,
)
from app.services.parsers.llm_fallback import extract_tabular_sheet_via_llm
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


def parse_excel_file(
    file_path: Path,
    requested_models: list[str] | None = None,
) -> tuple[
    list[ExtractedRegisterCandidate],
    list[ExtractedCommandCandidate],
    dict[str, list[dict[str, Any]]],
    list[str],
    list[str],
]:
    """
    Parse .xlsx/.xlsm/.xls/.csv files containing multi-table, multi-product register maps.

    Supports mid-sheet table transitions:
      - Holding / Input Registers (with Category > Sub Cat 1 > Sub Cat 2 hierarchy)
      - Coils / Discrete Inputs (Reference Register, Bit, Coil, Publish, or Reference maps)
      - Command Interface Instructions (Subsystem, Command Name, Command Number/Code, Tag, Parameters)
      - Reference lookup tables (Data Type specs, Unit Codes)
    """
    requested = [m.strip() for m in (requested_models or []) if m.strip()]
    sheets = _load_workbook_sheets(file_path)

    registers: list[ExtractedRegisterCandidate] = []
    commands: list[ExtractedCommandCandidate] = []
    reference_tables: dict[str, list[dict[str, Any]]] = {}
    detected_models: list[str] = []
    warnings: list[str] = []

    for sheet_name, rows in sheets:
        if not rows:
            continue

        mode: str | None = None
        field_cols: dict[str, int] = {}
        active_product_cols: dict[int, str] = {}
        active_extra_cols: dict[int, str] = {}
        fallback_models = _resolve_fallback_models(sheet_name, requested)

        cur_cat: str | None = None
        cur_sub1: str | None = None
        cur_sub2: str | None = None
        cur_subsystem: str | None = None

        found_any_table = False
        active_addr_col: int | None = None

        for row_idx, row in enumerate(rows):
            row_num = row_idx + 1

            is_numeric_data_row = (
                mode in ("registers", "coils")
                and active_addr_col is not None
                and active_addr_col < len(row)
                and isinstance(row[active_addr_col], (int, float))
                and not isinstance(row[active_addr_col], bool)
            )
            detected = None if is_numeric_data_row else classify_header_row(
                row=row,
                all_rows=rows,
                row_idx=row_idx,
                requested_models=requested,
                section_hint=sheet_name,
            )
            if detected is not None:
                mode, field_cols, product_cols, active_extra_cols = detected
                active_addr_col = (
                    field_cols.get("coil_address")
                    if mode == "coils" and "coil_address" in field_cols
                    else field_cols.get("address")
                )
                active_product_cols = select_product_columns(product_cols, requested)
                for m_name in active_product_cols.values():
                    if m_name not in detected_models:
                        detected_models.append(m_name)
                found_any_table = True
                cur_cat = cur_sub1 = cur_sub2 = cur_subsystem = None
                continue

            if mode is None:
                continue

            effective_fallback = (
                detected_models if (not active_product_cols and not requested and detected_models) else fallback_models
            )

            if mode == "registers":
                reg_items, cur_cat, cur_sub1, cur_sub2 = parse_register_row(
                    row=row,
                    source_file=file_path.name,
                    source_location=f"{sheet_name}!row:{row_num}",
                    section_label=sheet_name,
                    field_cols=field_cols,
                    product_cols=active_product_cols,
                    fallback_models=effective_fallback,
                    cur_cat=cur_cat,
                    cur_sub1=cur_sub1,
                    cur_sub2=cur_sub2,
                    extra_cols=active_extra_cols,
                    extraction_method="excel_table",
                    confidence=1.0,
                )
                registers.extend(reg_items)

            elif mode == "coils":
                coil_items, cur_cat, cur_sub1, cur_sub2 = parse_coil_row(
                    row=row,
                    source_file=file_path.name,
                    source_location=f"{sheet_name}!row:{row_num}",
                    section_label=sheet_name,
                    field_cols=field_cols,
                    product_cols=active_product_cols,
                    fallback_models=effective_fallback,
                    cur_cat=cur_cat,
                    cur_sub1=cur_sub1,
                    cur_sub2=cur_sub2,
                    extra_cols=active_extra_cols,
                    extraction_method="excel_coil_table",
                    confidence=1.0,
                )
                registers.extend(coil_items)

            elif mode == "commands":
                cmd_items, cur_subsystem = parse_command_row(
                    row=row,
                    source_file=file_path.name,
                    source_location=f"{sheet_name}!row:{row_num}",
                    field_cols=field_cols,
                    product_cols=active_product_cols,
                    fallback_models=effective_fallback,
                    cur_subsystem=cur_subsystem,
                    default_subsystem=sheet_name,
                    extra_cols=active_extra_cols,
                )
                commands.extend(cmd_items)

            elif mode == "data_types_ref":
                entry = parse_data_type_ref_row(row, field_cols)
                if entry:
                    reference_tables.setdefault("data_types", []).append(entry)

            elif mode == "unit_codes_ref":
                entry = parse_unit_code_ref_row(row, field_cols)
                if entry:
                    reference_tables.setdefault("unit_codes", []).append(entry)

            elif mode == "references_ref":
                entry = parse_reference_key_meaning_row(row, field_cols)
                if entry:
                    reference_tables.setdefault("references", []).append(entry)

        if not found_any_table and any(any(c is not None and str(c).strip() for c in r) for r in rows):
            sheet_lower = sheet_name.lower()
            looks_like_reg_sheet = any(
                kw in sheet_lower
                for kw in ("register", "coil", "holding", "input", "discrete", "modbus", "map", "point", "table", "sheet")
            )
            if registers and not looks_like_reg_sheet:
                warnings.append(f"Sheet '{sheet_name}' skipped: no register/coil/command table header detected.")
                continue
            sheet_fallback = detected_models if (not requested and detected_models) else fallback_models
            llm_regs, llm_warns = extract_tabular_sheet_via_llm(
                sheet_name=sheet_name,
                rows=rows,
                source_file=file_path.name,
                requested_models=requested,
                fallback_models=list(sheet_fallback),
            )
            warnings.extend(llm_warns)
            if llm_regs:
                registers.extend(llm_regs)
                for reg_cand in llm_regs:
                    if reg_cand.product_model not in detected_models:
                        detected_models.append(reg_cand.product_model)
            else:
                warnings.append(f"Sheet '{sheet_name}' skipped: no register/coil/command table header detected.")

    if not detected_models and (registers or commands):
        for m in fallback_models:
            if m not in detected_models:
                detected_models.append(m)

    return registers, commands, reference_tables, detected_models, warnings


def _load_workbook_sheets(file_path: Path) -> list[tuple[str, list[list[Any]]]]:
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        with file_path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = [list(row) for row in csv.reader(f)]
        return [(file_path.stem, rows)]

    if suffix == ".xls":
        book = xlrd.open_workbook(str(file_path))
        return [
            (sheet.name, [sheet.row_values(r) for r in range(sheet.nrows)])
            for sheet in book.sheets()
        ]

    wb = openpyxl.load_workbook(file_path, data_only=True, read_only=True)
    try:
        return [
            (name, [list(row) for row in wb[name].iter_rows(values_only=True)])
            for name in wb.sheetnames
        ]
    finally:
        wb.close()


def _resolve_fallback_models(sheet_name: str, requested_models: list[str]) -> list[str]:
    if not requested_models:
        return [sheet_name]
    for model in requested_models:
        if normalize_header(model) == normalize_header(sheet_name):
            return [model]
    return requested_models
