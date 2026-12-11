from dataclasses import dataclass, field
from functools import lru_cache
import re
from typing import Any

_RE_CTRL_WS = re.compile(r"[\r\n\t]+")
_RE_MULTI_WS = re.compile(r"\s+")
_RE_INLINE_WS = re.compile(r"[ \t\r\n]+")
_RE_HORIZ_WS = re.compile(r"[ \t]+")


@dataclass
class ExtractedRegisterCandidate:
    """Normalized raw register or coil row produced by any parser before selection."""

    product_model: str
    source_file: str
    source_location: str
    address: int
    name: str
    address_end: int | None = None
    protocol_address: int | None = None
    register_type: str = "holding"
    function_code: str | None = None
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
    support_marker: str | None = None
    extra_fields: dict[str, Any] = field(default_factory=dict)
    enrichment_metadata: dict[str, Any] = field(default_factory=dict)
    extraction_method: str = "deterministic"
    confidence: float = 1.0
    raw_row: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExtractedCommandCandidate:
    """Normalized Modbus command-interface instruction row."""

    product_model: str
    source_file: str
    source_location: str
    command_number: int
    command_name: str
    display_name: str | None = None
    command_tag: str | None = None
    subsystem: str | None = None
    register_type: str | None = None
    function_code: str | None = None
    protocol_address: int | None = None
    register_address: int | None = None
    no_of_registers: int | None = None
    data_type: str | None = None
    access_mode: str | None = None
    description: str | None = None
    parameters: list[str] = field(default_factory=list)
    user_notes: str | None = None
    unprotected_allowed: bool | None = None
    support_marker: str | None = None
    extra_fields: dict[str, Any] = field(default_factory=dict)
    enrichment_metadata: dict[str, Any] = field(default_factory=dict)


COLUMN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "address": (
        "address",
        "register",
        "register no",
        "reg no",
        "register #",
        "reg",
        "reg addr",
        "register address",
        "modbus address",
        "modbus register",
        "offset",
        "start address",
        "start reg",
        "addr",
    ),
    "address_end": ("end address", "end reg", "stop address"),
    "register_type": (
        "register type",
        "reg type",
        "register area",
        "reg area",
        "memory area",
        "modbus area",
        "modbus type",
        "object type",
    ),
    "function_code": ("function code", "fc", "func", "modbus fc", "supported fc"),
    "name": (
        "display name",
        "name",
        "data point",
        "datapoint",
        "point name",
        "item name",
        "object name",
        "parameter",
        "parameter name",
        "register name",
        "label",
        "tag",
        "signal",
        "mnemonic",
        "variable",
    ),
    "description": (
        "register content description",
        "content description",
        "register description",
        "description",
        "desc",
        "details",
        "meaning",
    ),
    "user_notes": ("user notes", "notes", "comment", "comments", "remarks"),
    "data_type": ("data type", "datatype", "type", "format", "encoding"),
    "size_words": (
        "no. of registers",
        "no of registers",
        "number of registers",
        "register count",
        "size",
        "size (int16)",
        "words",
        "word count",
        "length",
        "length registers",
        "register length",
        "word length",
        "num registers",
        "len",
        "registers",
        "num regs",
        "qty",
    ),
    "scale_factor": ("scale", "scale factor", "scaling", "multiplier", "resolution", "gain"),
    "unit": ("unit", "units", "uom", "eng unit"),
    "access_mode": ("access", "r/w", "rw", "read/write", "permission", "mode"),
    "chapter": ("chapter", "section", "category", "module"),
    "sub_cat_1": ("sub cat 1", "subcat 1", "subcategory 1", "sub category 1"),
    "sub_cat_2": ("sub cat 2", "subcat 2", "subcategory 2", "sub category 2"),
    "default_value": ("default", "default value", "factory default", "init"),
    "range_min": ("min", "min value", "minimum", "low"),
    "range_max": ("max", "max value", "maximum", "high"),
    "range_raw": ("range", "valid values", "values"),
    "non_volatile": ("nv", "non-volatile", "non volatile"),
    "enum_or_bitmask": ("enum", "bitmask", "bit mapping"),
    "reference_register": ("reference register", "ref register", "ref reg"),
    "bit_position": ("bit", "bit pos", "bit position"),
    "coil_address": ("coil", "coil address", "coil addr"),
    "publish": ("publish", "published"),
}

EXACT_ONLY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "address": ("reference", "ref", "point ref", "coil ref"),
    "register_type": ("table",),
    "name": ("point", "item"),
    "chapter": ("group", "block", "topic"),
    "range_raw": ("value",),
}

CHECKMARK_TRUTHY = {
    "x",
    "✓",
    "✔",
    "yes",
    "y",
    "true",
    "1",
    "supported",
    "all",
    "ok",
    "•",
    "o",
    "p",
    "r",
}
CHECKMARK_FALSY = {"", "-", "--", "---", "\u2013", "\u2014", "\u00b7", "n/a", "na", "no", "n", "false", "0", "none", "unsupported"}
EMPTY_PLACEHOLDERS = {"", "-", "--", "---", "\u2013", "\u2014", "\u00b7"}

DATA_TYPE_WORD_SIZES: dict[str, int] = {
    "BOOLEAN": 1,
    "INT16": 1,
    "UINT16": 1,
    "ENUM16": 1,
    "INT32": 2,
    "UINT32": 2,
    "BITMAP32": 2,
    "FLOAT32": 2,
    "FLOAT32/UINT32": 2,
    "4Q_FP_PF": 2,
    "INT64": 4,
    "UINT64": 4,
    "FLOAT64": 4,
    "DATETIME": 4,
    "DATE": 2,
    "TIME": 2,
    "BITMAP": 1,
}


def normalize_header(text: Any) -> str:
    """Lowercase and collapse whitespace/newlines for header matching."""
    if text is None:
        return ""
    s = text if isinstance(text, str) else str(text)
    if "\r" in s or "\n" in s or "\t" in s:
        s = _RE_CTRL_WS.sub(" ", s)
    s = s.strip().lower()
    if "  " in s:
        s = _RE_MULTI_WS.sub(" ", s)
    return s


_EXACT_FIELD_MAP: dict[str, str] = {}
for _fname, _syns in EXACT_ONLY_SYNONYMS.items():
    for _syn in _syns:
        _EXACT_FIELD_MAP.setdefault(_syn, _fname)
for _fname, _syns in COLUMN_SYNONYMS.items():
    for _syn in _syns:
        _EXACT_FIELD_MAP.setdefault(_syn, _fname)

_LONG_SYNONYMS: tuple[tuple[str, str], ...] = tuple(
    sorted(
        (
            (syn, fname)
            for fname, syns in COLUMN_SYNONYMS.items()
            for syn in syns
            if len(syn) >= 4
        ),
        key=lambda item: (-len(item[0]), item[1]),
    )
)


@lru_cache(maxsize=8192)
def _match_norm_column_field(norm: str) -> str | None:
    if not norm or len(norm) > 120:
        return None
    cleaned = re.sub(r"\s*\[\d+\]", "", norm).strip()
    exact = _EXACT_FIELD_MAP.get(cleaned) or _EXACT_FIELD_MAP.get(norm)
    if exact is not None:
        return exact
    for syn, field_name in _LONG_SYNONYMS:
        if cleaned.startswith(syn):
            return field_name
    for syn, field_name in _LONG_SYNONYMS:
        if syn in cleaned:
            return field_name
    return None


def match_column_field(header_text: str) -> str | None:
    """Return canonical field name for a column header, or None if unrecognized."""
    norm = normalize_header(header_text)
    if not norm:
        return None
    return _match_norm_column_field(norm)


def parse_address_value(raw: Any) -> tuple[int | None, int | None, str | None]:
    """Parse Modbus register addresses like '40001', '0x0BB8', or '3000-3001'."""
    if raw is None or isinstance(raw, bool):
        return None, None, None
    if isinstance(raw, (int, float)):
        val = int(raw)
        if val < 0 or val > 1_000_000:
            return None, None, None
        return val, None, infer_register_type_from_address(val)

    text = str(raw).strip()
    if not text or text in EMPTY_PLACEHOLDERS:
        return None, None, None

    modicon_match = re.match(r"^([134])[xX](\d+)$", text)
    if modicon_match:
        prefix, digits = modicon_match.group(1), modicon_match.group(2)
        val = int(digits)
        reg_map = {"1": "discrete_input", "3": "input", "4": "holding"}
        return val, None, reg_map[prefix]

    range_match = re.match(
        r"^(0x[0-9a-fA-F]+|\d[0-9a-fA-F]*[hH]|\d+)\s*(?:-|–|\.\.|to)\s*(0x[0-9a-fA-F]+|\d[0-9a-fA-F]*[hH]|\d+)$",
        text,
        re.IGNORECASE,
    )
    if range_match:
        start = _parse_single_int(range_match.group(1))
        end = _parse_single_int(range_match.group(2))
        if start is not None:
            return start, end, infer_register_type_from_address(start)

    single_match = re.match(r"^(0x[0-9a-fA-F]+|\d[0-9a-fA-F]*[hH]|\d+)(?:\s*\(.*\))?$", text, re.IGNORECASE)
    if single_match:
        start = _parse_single_int(single_match.group(1))
        if start is not None and 0 <= start <= 1_000_000:
            return start, None, infer_register_type_from_address(start)

    return None, None, None


def _parse_single_int(token: str) -> int | None:
    try:
        low = token.lower()
        if low.startswith("0x"):
            return int(token, 16)
        if low.endswith("h") and len(token) > 1:
            return int(token[:-1], 16)
        return int(token)
    except ValueError:
        return None


def infer_register_type_from_address(address: int) -> str:
    """Infer Modbus register table from classic 5/6-digit addressing when omitted."""
    if 1 <= address <= 9999:
        return "holding"
    if 10001 <= address <= 19999 or 100001 <= address <= 199999:
        return "discrete_input"
    if 30001 <= address <= 39999 or 300001 <= address <= 399999:
        return "input"
    if 40001 <= address <= 49999 or 400001 <= address <= 499999:
        return "holding"
    return "holding"


def infer_register_type_from_section(section_text: str | None) -> str | None:
    """Infer Modbus table type from a section heading or sheet title."""
    if not section_text:
        return None
    norm = normalize_header(section_text)
    if "coil" in norm:
        return "coil"
    if "discrete input" in norm or "discrete status" in norm:
        return "discrete_input"
    if "input register" in norm or (re.search(r"\binput\b", norm) and "holding" not in norm):
        return "input"
    if "holding register" in norm or re.search(r"\bholding\b", norm):
        return "holding"
    return None


def resolve_register_type(
    address: int,
    explicit_type: str | None,
    inferred_from_address: str | None,
    section_text: str | None = None,
) -> str:
    """Combine explicit column value, 5/6-digit Modbus prefix, and section heading."""
    if explicit_type:
        norm = normalize_header(explicit_type)
        if "coil" in norm:
            return "coil"
        if "discrete" in norm:
            return "discrete_input"
        if "input" in norm:
            return "input"
        if "holding" in norm:
            return "holding"
        return explicit_type.lower()

    has_standard_modicon_prefix = (
        10001 <= address <= 19999
        or 30001 <= address <= 39999
        or 40001 <= address <= 49999
        or 100001 <= address <= 199999
        or 300001 <= address <= 399999
        or 400001 <= address <= 499999
    )
    if has_standard_modicon_prefix and inferred_from_address:
        return inferred_from_address

    section_type = infer_register_type_from_section(section_text)
    if section_type:
        return section_type

    return (inferred_from_address or "holding").lower()


@lru_cache(maxsize=2048)
def _normalize_data_type_str(s: str) -> str | None:
    cleaned = clean_str(s)
    if not cleaned:
        return None
    text = normalize_header(cleaned)

    if "4q" in text and "pf" in text:
        return "4Q_FP_PF"
    if "float32" in text and ("int32u" in text or "uint32" in text):
        return "FLOAT32/UINT32"
    if "datetime" in text:
        return "DATETIME"
    if text == "date":
        return "DATE"
    if text == "time":
        return "TIME"
    if text.startswith("portal"):
        return cleaned.upper()[:48]
    if any(k in text for k in ("float64", "double", "real64")):
        return "FLOAT64"
    if any(k in text for k in ("float32", "float", "real", "ieee", "fp32")):
        return "FLOAT32"
    if any(k in text for k in ("uint64", "int64u", "u64")):
        return "UINT64"
    if any(k in text for k in ("int64", "s64")):
        return "INT64"
    if any(k in text for k in ("uint32", "int32u", "u32", "dword", "unsigned 32", "ulong", "unsigned long")):
        return "UINT32"
    if any(k in text for k in ("int32", "s32", "signed 32", "long")):
        return "INT32"
    if any(k in text for k in ("uint16", "int16u", "u16", "word", "unsigned 16", "ushort", "unsigned integer", "unsigned int")):
        return "UINT16"
    if any(k in text for k in ("int16", "s16", "signed 16", "short", "signed integer", "signed int")):
        return "INT16"
    if any(k in text for k in ("utf", "ascii", "string", "char", "str")):
        return "UTF8"
    if "bitmap32" in text:
        return "BITMAP32"
    if "enum16" in text:
        return "ENUM16"
    if any(k in text for k in ("bit", "mask", "flag")):
        return "BITMAP"
    if any(k in text for k in ("bool", "coil")):
        return "BOOLEAN"
    return cleaned.upper()[:48]


def normalize_data_type(raw: Any) -> str | None:
    """Normalize diverse vendor data type spellings into canonical codes."""
    if raw is None:
        return None
    return _normalize_data_type_str(raw if isinstance(raw, str) else str(raw))


def infer_size_words(data_type: str | None, raw_size: Any = None) -> int | None:
    """Parse word size or infer from normalized data type (including STRING(N)/UTF8 lengths)."""
    cleaned_size = clean_str(raw_size)
    if cleaned_size is not None:
        match = re.search(r"\d+", cleaned_size)
        if match:
            val = int(match.group(0))
            if 0 <= val <= 65535:
                return val
    if data_type:
        if data_type in DATA_TYPE_WORD_SIZES:
            return DATA_TYPE_WORD_SIZES[data_type]
        str_match = re.match(r"^(?:STRING|CHAR|ASCII|UTF8)\s*[\[(]?(\d+)[\])]?$", data_type, re.IGNORECASE)
        if str_match:
            byte_len = int(str_match.group(1))
            if 1 <= byte_len <= 512:
                return max(1, (byte_len + 1) // 2)
    return None


@lru_cache(maxsize=1024)
def _normalize_access_mode_str(s: str) -> str | None:
    cleaned = clean_str(s)
    if not cleaned:
        return None
    text = normalize_header(cleaned)
    if text == "rwc":
        return "RWC"
    if text in ("rw", "r/w", "read/write", "read-write", "read write", "w/r"):
        return "R/W"
    if text in ("r", "ro", "read", "read-only", "read only"):
        return "R"
    if text in ("w", "wo", "write", "write-only", "write only"):
        return "W"
    if "read" in text and "write" in text:
        return "R/W"
    if "read" in text:
        return "R"
    if "write" in text:
        return "W"
    return cleaned.upper()[:16]


def normalize_access_mode(raw: Any) -> str | None:
    """Normalize access strings like RO, RW, RWC, Read/Write into R, W, R/W, or RWC."""
    if raw is None:
        return None
    return _normalize_access_mode_str(raw if isinstance(raw, str) else str(raw))


def get_support_marker(val: Any) -> str | None:
    """Return support marker ('Y', 'O', 'R', 'X', etc.) if cell is checked/supported, else None."""
    if val is None:
        return None
    if isinstance(val, bool):
        return "Y" if val else None
    if isinstance(val, (int, float)):
        return str(int(val)) if val != 0 else None
    norm = normalize_header(val)
    if norm in CHECKMARK_TRUTHY:
        return str(val).strip().upper()[:16]
    return None


def is_checkmark_truthy(val: Any) -> bool:
    """Return True if an Excel cell represents a checked/supported product marker."""
    return get_support_marker(val) is not None


def clean_str(val: Any) -> str | None:
    """Strip cell string and return None when empty or placeholder ('---', '--', '-')."""
    if val is None:
        return None
    s = val if isinstance(val, str) else str(val)
    text = _RE_INLINE_WS.sub(" ", s).strip() if ("\t" in s or "\r" in s or "\n" in s or "  " in s) else s.strip()
    if text in EMPTY_PLACEHOLDERS:
        return None
    return text


def clean_multiline_str(val: Any) -> str | None:
    """Preserve meaningful line breaks in User Notes while returning None for placeholders."""
    if val is None:
        return None
    lines = [_RE_HORIZ_WS.sub(" ", ln).strip() for ln in str(val).splitlines()]
    joined = "\n".join(ln for ln in lines if ln)
    if not joined or joined in EMPTY_PLACEHOLDERS:
        return None
    return joined


def parse_bool_flag(val: Any) -> bool | None:
    """Parse 'Y'/'N' or boolean flags into True/False/None."""
    cleaned = clean_str(val)
    if cleaned is None:
        return None
    norm = cleaned.lower()
    if norm in ("y", "yes", "true", "1"):
        return True
    if norm in ("n", "no", "false", "0"):
        return False
    return None


def parse_range_bounds(raw_range: Any) -> tuple[str | None, str | None, str | None]:
    """Extract (range_min, range_max, range_raw) from strings like '0 – 32,767'."""
    raw = clean_multiline_str(raw_range)
    if not raw:
        return None, None, None
    single_line = re.sub(r"\s+", " ", raw).strip()
    m = re.match(
        r"^\s*([-+]?\s*0x[0-9a-fA-F]+|[-+]?\d[\d,]*(?:\.\d+)?)\s*(?:–|-|to|\.\.)\s*([-+]?\s*0x[0-9a-fA-F]+|[-+]?\d[\d,]*(?:\.\d+)?)\s*$",
        single_line,
        re.IGNORECASE,
    )
    if m:
        r_min = m.group(1).replace(",", "").strip()[:64]
        r_max = m.group(2).replace(",", "").strip()[:64]
        return r_min, r_max, single_line
    return None, None, raw


def parse_enum_or_bitmask(*texts: str | None) -> dict[str, str] | None:
    """Extract key=value or Bit XX=meaning pairs from User Notes / Range text."""
    mapping: dict[str, str] = {}
    for text in texts:
        if not text:
            continue
        for line in str(text).splitlines():
            line_clean = line.strip()
            if not line_clean:
                continue
            m_bit = re.match(r"^(Bit\s+\d+(?:\s*[-–]\s*\d+)?)\s*=\s*(.+)$", line_clean, re.IGNORECASE)
            if m_bit:
                mapping[m_bit.group(1).strip()] = m_bit.group(2).strip()
                continue
            m_kv = re.match(r"^(0x[0-9a-fA-F]+|-?\d+)\s*=\s*(.+)$", line_clean)
            if m_kv:
                mapping[m_kv.group(1).strip()] = m_kv.group(2).strip()
    return mapping if mapping else None
