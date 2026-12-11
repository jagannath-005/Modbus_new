from concurrent.futures import ThreadPoolExecutor
import json
import re
from typing import Any

from app.config import get_settings
from app.services.llm_client import post_llm_json
from app.services.parsers.base import (
    DATA_TYPE_WORD_SIZES,
    ExtractedCommandCandidate,
    ExtractedRegisterCandidate,
    clean_multiline_str,
    clean_str,
    infer_size_words,
    normalize_access_mode,
    normalize_data_type,
    normalize_header,
    parse_address_value,
    resolve_register_type,
)

_GENERIC_NAME_RE = re.compile(r"^(?:register|coil|reg)[_\s-]*\d+$", re.IGNORECASE)
_SNAKE_IDENT_RE = re.compile(r"^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+$")
_REG_HINT_IN_PARAM_RE = re.compile(r"(?:reg(?:ister)?\s*#?\s*|@|\()(0x[0-9a-fA-F]+|\d{1,6})\)?", re.IGNORECASE)

_EXPLICIT_ADDR_KEYS = {
    "address",
    "physical address",
    "phys address",
    "protocol address",
    "pdu address",
    "wire address",
    "hex address",
    "modbus address",
    "starting address",
    "offset",
    "start address",
}

_ANALOG_UNITS = {"v", "kv", "mv", "a", "ka", "ma", "w", "kw", "mw", "va", "kva", "var", "kvar", "wh", "kwh", "vah", "varh", "hz", "pf", "%", "c", "deg", "degrees c", "bar", "psi", "rpm"}


def _post_enrichment_llm(system_prompt: str, user_content: str, timeout: float = 10.0) -> dict[str, Any]:
    return post_llm_json(system_prompt, user_content, timeout=timeout)


def _detect_file_addressing_conventions(
    candidates: list[ExtractedRegisterCandidate],
) -> dict[str, str]:
    """Determine addressing convention ('modicon', '0-based', '1-based') per source file."""
    addrs_by_file: dict[str, list[int]] = {}
    hint_zero_by_file: dict[str, bool] = {}

    for cand in candidates:
        addrs_by_file.setdefault(cand.source_file, []).append(cand.address)
        if cand.source_file not in hint_zero_by_file:
            hint_text = f"{cand.chapter or ''} {' '.join(cand.extra_fields.keys())}".lower()
            if "0-based" in hint_text or "zero-based" in hint_text or "pdu" in hint_text:
                hint_zero_by_file[cand.source_file] = True

    conventions: dict[str, str] = {}
    for src_file, addrs in addrs_by_file.items():
        if any(
            10001 <= a <= 19999
            or 30001 <= a <= 39999
            or 40001 <= a <= 49999
            or 100001 <= a <= 199999
            or 300001 <= a <= 399999
            or 400001 <= a <= 499999
            for a in addrs
        ):
            conventions[src_file] = "modicon"
        elif hint_zero_by_file.get(src_file) or (addrs and min(addrs) == 0):
            conventions[src_file] = "0-based"
        else:
            conventions[src_file] = "1-based"
    return conventions


def _extract_explicit_protocol_address(extra_fields: dict[str, Any] | None) -> int | None:
    if not extra_fields:
        return None
    for key, val in extra_fields.items():
        norm_k = normalize_header(key)
        if norm_k in _EXPLICIT_ADDR_KEYS or "physical address" in norm_k or "protocol address" in norm_k:
            parsed, _, _ = parse_address_value(val)
            if parsed is not None:
                return parsed
    return None


def compute_protocol_address(
    register_addr: int,
    convention: str = "1-based",
    extra_fields: dict[str, Any] | None = None,
    register_type: str | None = None,
) -> tuple[int, str]:
    """Compute 0-based Modbus protocol address alongside the register number."""
    explicit = _extract_explicit_protocol_address(extra_fields)
    if explicit is not None:
        return explicit, "explicit_column"

    rtype = (register_type or "holding").lower()
    if rtype == "holding" and 400001 <= register_addr <= 499999:
        return register_addr - 400001, "modicon_6digit"
    if rtype == "input" and 300001 <= register_addr <= 399999:
        return register_addr - 300001, "modicon_6digit"
    if rtype == "discrete_input" and 100001 <= register_addr <= 199999:
        return register_addr - 100001, "modicon_6digit"
    if rtype == "holding" and 40001 <= register_addr <= 49999:
        return register_addr - 40001, "modicon"
    if rtype == "input" and 30001 <= register_addr <= 39999:
        return register_addr - 30001, "modicon"
    if rtype == "discrete_input" and 10001 <= register_addr <= 19999:
        return register_addr - 10001, "modicon"

    if convention == "0-based":
        return register_addr, "0-based"
    return max(0, register_addr - 1), "1-based"


def infer_display_name(
    raw_name: str,
    description: str | None = None,
    command_tag: str | None = None,
) -> tuple[str, bool]:
    """Return clean human-readable Display Name and whether it was derived/reformatted."""
    cleaned = clean_str(raw_name) or raw_name.strip()
    if _GENERIC_NAME_RE.match(cleaned) and description:
        first_line = clean_str(description.splitlines()[0])
        if first_line and len(first_line) <= 140:
            return first_line[:255], True

    if _SNAKE_IDENT_RE.match(cleaned):
        tokens = [t for t in cleaned.split("_") if t]
        if tokens and tokens[0].upper() == "C" and len(tokens) > 1:
            tokens = tokens[1:]
        pretty = " ".join(tok if (tok.isupper() and len(tok) <= 4) else tok.capitalize() for tok in tokens)
        if pretty and pretty != cleaned:
            return pretty[:255], True

    return cleaned[:255], False


def infer_function_code(
    register_type: str,
    access_mode: str | None,
    size_words: int | None = None,
) -> str:
    """Derive standard Modbus function code(s) from table type, access mode, and register length."""
    rtype = (register_type or "holding").lower()
    acc = (access_mode or "").upper()
    if rtype == "coil":
        if acc == "R":
            return "01"
        if acc == "W":
            return "05 / 15"
        return "01 / 05 / 15"
    if rtype == "discrete_input":
        return "02"
    if rtype == "input":
        return "04"
    if acc == "R":
        return "03"
    if acc == "W":
        return "16" if (size_words and size_words > 1) else "06 / 16"
    if size_words and size_words > 1:
        return "03 / 16"
    return "03 / 06 / 16"


def _build_ref_type_sizes(reference_tables: dict[str, list[dict[str, Any]]] | None) -> dict[str, int]:
    ref_sizes: dict[str, int] = {}
    for entry in (reference_tables or {}).get("data_types", []):
        dt = normalize_data_type(entry.get("data_type"))
        raw_len = entry.get("register_length")
        if dt and raw_len is not None:
            parsed = infer_size_words(dt, raw_len)
            if parsed is not None:
                ref_sizes[dt] = parsed
    return ref_sizes


def _apply_heuristic_register_enrichment(
    cand: ExtractedRegisterCandidate,
    convention: str,
    ref_type_sizes: dict[str, int],
) -> None:
    meta = dict(cand.enrichment_metadata or {})
    inferred_fields = set(meta.get("inferred_fields", []))

    # 1. Refine register_type when writable holding/coil was defaulted poorly
    acc = normalize_access_mode(cand.access_mode) or cand.access_mode
    if acc in ("W", "R/W", "RWC") and cand.register_type in ("input", "discrete_input"):
        cand.register_type = "coil" if cand.data_type == "BOOLEAN" else "holding"
        inferred_fields.add("register_type")

    # 2. Address (protocol offset) vs Register
    if cand.protocol_address is None:
        proto_addr, basis = compute_protocol_address(
            cand.address, convention, cand.extra_fields, cand.register_type
        )
        cand.protocol_address = proto_addr
        meta["addressing_convention"] = basis
        if basis != "explicit_column":
            inferred_fields.add("protocol_address")

    # 3. Display Name
    if not cand.display_name:
        disp, was_derived = infer_display_name(cand.name, cand.description)
        cand.display_name = disp
        if was_derived:
            inferred_fields.add("display_name")

    # 4. No. of Registers (size_words) & Data Type
    if cand.size_words is None:
        if cand.address_end is not None and cand.address_end >= cand.address:
            span = cand.address_end - cand.address + 1
            if 1 <= span <= 65535:
                cand.size_words = span
                inferred_fields.add("size_words")
        if cand.size_words is None and cand.data_type:
            resolved_sz = ref_type_sizes.get(cand.data_type) or infer_size_words(cand.data_type)
            if resolved_sz is not None:
                cand.size_words = resolved_sz
                inferred_fields.add("size_words")
        if cand.size_words is None and cand.register_type in ("coil", "discrete_input"):
            cand.size_words = 1
            inferred_fields.add("size_words")

    if cand.data_type is None:
        inferred_dt: str | None = None
        name_low = cand.name.lower()
        if cand.register_type in ("coil", "discrete_input"):
            inferred_dt = "BOOLEAN"
        elif cand.enum_or_bitmask or any(
            k in name_low for k in ("alarm register", "status register", "config register", "bitmap", "bitmask")
        ):
            inferred_dt = "BITMAP"
        elif cand.size_words == 1:
            if any(k in name_low for k in ("bit", "mask", "status", "alarm", "flag")):
                inferred_dt = "BITMAP"
            elif cand.range_min and cand.range_min.startswith("-"):
                inferred_dt = "INT16"
            else:
                inferred_dt = "UINT16"
        elif cand.size_words == 2:
            unit_norm = normalize_header(cand.unit) if cand.unit else ""
            if unit_norm in _ANALOG_UNITS or "float" in (cand.description or "").lower():
                inferred_dt = "FLOAT32"
            else:
                inferred_dt = "UINT32"
        elif cand.size_words == 4:
            inferred_dt = "DATETIME" if "time" in name_low or "date" in name_low else "UINT64"
        if inferred_dt is not None:
            cand.data_type = inferred_dt
            inferred_fields.add("data_type")

    # 5. Function Code
    if not cand.function_code:
        cand.function_code = infer_function_code(cand.register_type, acc, cand.size_words)
        inferred_fields.add("function_code")

    # 6. Ensure rich description/details fallback if empty and extra/chapter exist
    if not cand.description and cand.enum_or_bitmask:
        cand.description = ", ".join(f"{k}={v}" for k, v in list(cand.enum_or_bitmask.items())[:8])
        inferred_fields.add("description")

    meta["inferred_fields"] = sorted(inferred_fields)
    cand.enrichment_metadata = meta


def _llm_refine_incomplete_registers(
    candidates: list[ExtractedRegisterCandidate],
) -> None:
    """
    Use optional LLM in deduplicated batches to enrich Display Name, Register Type,
    Function Code, Data Type, No. of Registers, and human Details when missing/ambiguous.
    """
    settings = get_settings()
    if not settings.llm_fallback_enabled or not settings.llm_api_key or not settings.llm_api_key.strip():
        return

    # Select unique register signatures genuinely missing core technical fields or using generic placeholders
    unique_rows: dict[tuple[int, str, str], ExtractedRegisterCandidate] = {}
    for cand in candidates:
        meta = cand.enrichment_metadata or {}
        inferred = set(meta.get("inferred_fields", []))
        needs_help = (
            "data_type" in inferred
            or cand.data_type is None
            or cand.size_words is None
            or _GENERIC_NAME_RE.match(cand.name) is not None
        )
        if not needs_help:
            continue
        sig = (cand.address, cand.register_type, cand.name)
        if sig not in unique_rows:
            unique_rows[sig] = cand
        if len(unique_rows) >= 75:
            break

    if not unique_rows:
        return

    items = list(unique_rows.items())
    batches = [items[i : i + 25] for i in range(0, len(items), 25)]
    system_prompt = (
        "You are a Modbus protocol engineer. For each register item below, infer accurate Modbus fields.\n"
        "Return JSON: {'items': [{'idx': int, 'display_name': str|null, 'register_type': 'holding'|'input'|'coil'|'discrete_input'|null, "
        "'function_code': str|null, 'no_of_registers': int|null, 'data_type': str|null, 'description': str|null}]}.\n"
        "Only provide confident technical values; keep existing clear values concise."
    )

    def _call_batch(batch: list[tuple[tuple[int, str, str], ExtractedRegisterCandidate]]) -> list[dict[str, Any]]:
        payload = [
            {
                "idx": idx,
                "register": cand.address,
                "protocol_address": cand.protocol_address,
                "name": cand.name,
                "register_type": cand.register_type,
                "data_type": cand.data_type,
                "no_of_registers": cand.size_words,
                "access": cand.access_mode,
                "unit": cand.unit,
                "chapter": cand.chapter,
                "description": cand.description,
            }
            for idx, (_, cand) in enumerate(batch)
        ]
        try:
            parsed = _post_enrichment_llm(system_prompt, json.dumps({"registers": payload}, ensure_ascii=False), timeout=10.0)
            return parsed.get("items", []) or []
        except Exception:
            return []

    enriched_by_sig: dict[tuple[int, str, str], dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
        for batch, out_items in zip(batches, pool.map(_call_batch, batches)):
            for obj in out_items:
                if not isinstance(obj, dict):
                    continue
                idx = obj.get("idx")
                if isinstance(idx, int) and 0 <= idx < len(batch):
                    sig = batch[idx][0]
                    enriched_by_sig[sig] = obj

    if not enriched_by_sig:
        return

    for cand in candidates:
        sig = (cand.address, cand.register_type, cand.name)
        upd = enriched_by_sig.get(sig)
        if not upd:
            continue
        meta = dict(cand.enrichment_metadata or {})
        inferred = set(meta.get("inferred_fields", []))
        if clean_str(upd.get("display_name")) and (
            "display_name" in inferred or _GENERIC_NAME_RE.match(cand.name) or _SNAKE_IDENT_RE.match(cand.name)
        ):
            cand.display_name = clean_str(upd["display_name"])[:255]
            inferred.add("display_name")
        if clean_str(upd.get("data_type")) and (cand.data_type is None or "data_type" in inferred):
            dt = normalize_data_type(upd["data_type"])
            if dt:
                cand.data_type = dt
                inferred.add("data_type")
        if (
            isinstance(upd.get("no_of_registers"), int)
            and 1 <= upd["no_of_registers"] <= 65535
            and (cand.size_words is None or "size_words" in inferred)
        ):
            cand.size_words = upd["no_of_registers"]
            inferred.add("size_words")
        if clean_str(upd.get("function_code")) and (not cand.function_code or "function_code" in inferred):
            cand.function_code = clean_str(upd["function_code"])[:64]
            inferred.add("function_code")
        if clean_multiline_str(upd.get("description")) and not cand.description:
            cand.description = clean_multiline_str(upd["description"])
            inferred.add("description")
        if upd.get("register_type") in ("holding", "input", "coil", "discrete_input") and "register_type" in inferred:
            cand.register_type = upd["register_type"]
        meta["llm_enriched"] = True
        meta["inferred_fields"] = sorted(inferred)
        cand.enrichment_metadata = meta


def _find_command_base_register(candidates: list[ExtractedRegisterCandidate]) -> int | None:
    for cand in candidates:
        low = f"{cand.name} {cand.chapter or ''}".lower()
        if any(k in low for k in ("command semaphore", "command code", "command register", "cmd code")):
            return cand.address
    return None


def _enrich_commands(
    commands: list[ExtractedCommandCandidate],
    candidates: list[ExtractedRegisterCandidate],
    conventions: dict[str, str],
) -> None:
    if not commands:
        return
    base_cmd_reg = _find_command_base_register(candidates)

    for cmd in commands:
        meta = dict(cmd.enrichment_metadata or {})
        inferred = set(meta.get("inferred_fields", []))

        if not cmd.display_name:
            disp, was_derived = infer_display_name(cmd.command_name, cmd.user_notes, cmd.command_tag)
            cmd.display_name = disp
            if was_derived:
                inferred.add("display_name")

        # Try extracting target register from parameters or matching command register in doc
        if cmd.register_address is None:
            joined_params = " ".join(cmd.parameters or [])
            match = _REG_HINT_IN_PARAM_RE.search(joined_params)
            if match:
                parsed_addr, _, _ = parse_address_value(match.group(1))
                if parsed_addr is not None:
                    cmd.register_address = parsed_addr
                    inferred.add("register_address")
            elif base_cmd_reg is not None:
                cmd.register_address = base_cmd_reg
                inferred.add("register_address")

        if cmd.register_address is not None and cmd.protocol_address is None:
            conv = conventions.get(cmd.source_file, "1-based")
            proto_addr, _ = compute_protocol_address(
                cmd.register_address, conv, cmd.extra_fields, cmd.register_type or "holding"
            )
            cmd.protocol_address = proto_addr
            inferred.add("protocol_address")

        if not cmd.register_type:
            joined = f"{cmd.command_name} {cmd.user_notes or ''}".lower()
            cmd.register_type = "coil" if "coil" in joined else "holding"
            inferred.add("register_type")

        if not cmd.access_mode:
            cmd.access_mode = "W"
            inferred.add("access_mode")

        if cmd.no_of_registers is None:
            param_count = len(cmd.parameters or [])
            cmd.no_of_registers = max(1, param_count) if param_count else 1
            inferred.add("no_of_registers")

        if not cmd.data_type:
            if cmd.register_type == "coil":
                cmd.data_type = "BOOLEAN"
            elif cmd.no_of_registers and cmd.no_of_registers > 1:
                cmd.data_type = f"UINT16[{cmd.no_of_registers}]"
            else:
                cmd.data_type = "UINT16"
            inferred.add("data_type")

        if not cmd.function_code:
            if cmd.register_type == "coil":
                cmd.function_code = "05 / 15"
            elif cmd.no_of_registers and cmd.no_of_registers > 1:
                cmd.function_code = "16"
            else:
                cmd.function_code = "06 / 16"
            inferred.add("function_code")

        if not cmd.description:
            parts = []
            if cmd.subsystem:
                parts.append(f"Subsystem: {cmd.subsystem}")
            if cmd.parameters:
                parts.append("Params: " + "; ".join(cmd.parameters[:6]))
            if cmd.user_notes:
                parts.append(cmd.user_notes)
            cmd.description = " | ".join(parts) if parts else cmd.command_name
            inferred.add("description")

        meta["inferred_fields"] = sorted(inferred)
        cmd.enrichment_metadata = meta

    # Optional LLM batch enrichment for unique commands
    settings = get_settings()
    if not settings.llm_fallback_enabled or not settings.llm_api_key or not settings.llm_api_key.strip():
        return

    unique_cmds: dict[tuple[int, str], ExtractedCommandCandidate] = {}
    for cmd in commands:
        key = (cmd.command_number, cmd.command_name)
        if key not in unique_cmds:
            unique_cmds[key] = cmd
        if len(unique_cmds) >= 40:
            break

    payload = [
        {
            "idx": idx,
            "command_number": cmd.command_number,
            "command_tag": cmd.command_tag,
            "command_name": cmd.command_name,
            "subsystem": cmd.subsystem,
            "register_address": cmd.register_address,
            "parameters": cmd.parameters[:6],
            "user_notes": cmd.user_notes,
        }
        for idx, cmd in enumerate(unique_cmds.values())
    ]
    system_prompt = (
        "Enrich these Modbus command instructions. Return JSON: "
        "{'commands': [{'idx': int, 'display_name': str|null, 'register_type': 'holding'|'coil'|null, "
        "'function_code': str|null, 'no_of_registers': int|null, 'data_type': str|null, 'description': str|null}]}."
    )
    try:
        parsed = _post_enrichment_llm(system_prompt, json.dumps({"commands": payload}, ensure_ascii=False), timeout=10.0)
        enriched_map: dict[tuple[int, str], dict[str, Any]] = {}
        keys = list(unique_cmds.keys())
        for item in parsed.get("commands", []) or []:
            idx = item.get("idx")
            if isinstance(idx, int) and 0 <= idx < len(keys):
                enriched_map[keys[idx]] = item
        for cmd in commands:
            upd = enriched_map.get((cmd.command_number, cmd.command_name))
            if not upd:
                continue
            meta = dict(cmd.enrichment_metadata or {})
            inferred = set(meta.get("inferred_fields", []))
            if clean_str(upd.get("display_name")):
                cmd.display_name = clean_str(upd["display_name"])[:255]
                inferred.add("display_name")
            if upd.get("register_type") in ("holding", "coil"):
                cmd.register_type = upd["register_type"]
            if clean_str(upd.get("function_code")):
                cmd.function_code = clean_str(upd["function_code"])[:64]
            if isinstance(upd.get("no_of_registers"), int) and 1 <= upd["no_of_registers"] <= 65535:
                cmd.no_of_registers = upd["no_of_registers"]
            if clean_str(upd.get("data_type")):
                cmd.data_type = normalize_data_type(upd["data_type"]) or clean_str(upd["data_type"])[:64]
            if clean_multiline_str(upd.get("description")):
                cmd.description = clean_multiline_str(upd["description"])
                inferred.add("description")
            meta["llm_enriched"] = True
            meta["inferred_fields"] = sorted(inferred)
            cmd.enrichment_metadata = meta
    except Exception:
        pass


def enrich_candidates_and_commands(
    candidates: list[ExtractedRegisterCandidate],
    commands: list[ExtractedCommandCandidate],
    reference_tables: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, str]:
    """Run fast heuristics across all registers & commands plus batched LLM refinement if enabled."""
    conventions = _detect_file_addressing_conventions(candidates)
    ref_type_sizes = _build_ref_type_sizes(reference_tables)

    for cand in candidates:
        conv = conventions.get(cand.source_file, "1-based")
        _apply_heuristic_register_enrichment(cand, conv, ref_type_sizes)

    _llm_refine_incomplete_registers(candidates)
    _enrich_commands(commands, candidates, conventions)
    return conventions
