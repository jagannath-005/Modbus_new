from pathlib import Path

from app.services.parsers.base import normalize_access_mode, normalize_data_type, parse_address_value
from app.services.parsers.excel_parser import parse_excel_file
from app.services.parsers.pdf_parser import parse_pdf_file


def test_normalization_helpers():
    assert parse_address_value("40001") == (40001, None, "holding")
    assert parse_address_value("0x0BB8") == (3000, None, "holding")
    assert parse_address_value("3000-3001") == (3000, 3001, "holding")
    assert parse_address_value("30100") == (30100, None, "input")

    assert normalize_data_type("Float32") == "FLOAT32"
    assert normalize_data_type("Unsigned 16") == "UINT16"
    assert normalize_data_type("INT16U") == "UINT16"
    assert normalize_data_type("INT32U") == "UINT32"
    assert normalize_access_mode("RO") == "R"
    assert normalize_access_mode("Read/Write") == "R/W"
    assert normalize_access_mode("RWC") == "RWC"


def test_parse_excel_multi_product_checked(sample_excel_path: Path):
    candidates, commands, ref_tables, detected_models, warnings = parse_excel_file(
        sample_excel_path, requested_models=["EM6400_Base", "PM2000_BasePlus", "PM7000"]
    )

    assert commands == []
    assert ref_tables == {}
    assert warnings == []
    assert detected_models == ["EM6400_Base", "PM2000_BasePlus", "PM7000"]

    # 4 register rows x 3 models = 12 candidates (10 supported + 2 NOT_SUPPORTED)
    assert len(candidates) == 12

    em_addrs = sorted(c.address for c in candidates if c.product_model == "EM6400_Base")
    pm2_addrs = sorted(c.address for c in candidates if c.product_model == "PM2000_BasePlus")
    pm7_addrs = sorted(c.address for c in candidates if c.product_model == "PM7000")

    assert em_addrs == [3000, 3020, 4000, 4099]
    assert pm2_addrs == [3000, 3020, 4000, 4099]
    assert pm7_addrs == [3000, 3020, 4000, 4099]

    em_4000 = next(c for c in candidates if c.address == 4000 and c.product_model == "EM6400_Base")
    assert em_4000.support_marker == "NOT_SUPPORTED"
    pm2_3020 = next(c for c in candidates if c.address == 3020 and c.product_model == "PM2000_BasePlus")
    assert pm2_3020.support_marker == "NOT_SUPPORTED"

    curr = next(c for c in candidates if c.address == 3000 and c.product_model == "EM6400_Base")
    assert curr.address == 3000
    assert curr.size_words == 2
    assert curr.address_end is None
    assert curr.data_type == "FLOAT32"
    assert curr.access_mode == "R"
    assert curr.unit == "A"


def test_parse_pdf_single_product_multipage(sample_pdf_path: Path):
    candidates, commands, ref_tables, detected_models, low_conf_pages, warnings = parse_pdf_file(
        sample_pdf_path, product_model="PM7000"
    )

    assert commands == []
    assert ref_tables == {}
    assert detected_models == ["PM7000"]
    assert low_conf_pages == []
    assert warnings == []
    assert len(candidates) == 4

    by_addr = {c.address: c for c in candidates}
    assert by_addr[3054].name == "Active Power Total"
    assert by_addr[3054].address == 3054
    assert by_addr[3054].size_words == 2
    assert by_addr[3054].address_end is None
    assert "Chapter 3" in (by_addr[3054].chapter or "")

    # Page 2 continued without repeating header row and picked up Chapter 4 heading
    assert by_addr[6000].name == "Modbus Baud Rate"
    assert by_addr[6000].access_mode == "R/W"
    assert "Chapter 4" in (by_addr[6000].chapter or "")


def test_parse_pdf_multimodel_all_sections(sample_multimodel_pdf_path: Path):
    regs, cmds, refs, detected_models, low_conf_pages, warnings = parse_pdf_file(
        sample_multimodel_pdf_path, product_model="OD500"
    )

    assert low_conf_pages == []
    assert warnings == []
    assert detected_models == ["OD510", "OD530", "OD550"]

    # Page 1 Input (30001*3 + 30007*2 + 30012*1 = 6)
    # Page 2 Holding (40001*2 + 40002*3 = 5)
    # Page 2 Coils (00001*3 + 00004*2 + 00006*3 = 8)
    # Total = 24 candidate rows across 3 models (19 supported + 5 NOT_SUPPORTED)
    assert len(regs) == 24

    od510_regs = [r for r in regs if r.product_model == "OD510"]
    od530_regs = [r for r in regs if r.product_model == "OD530"]
    od550_regs = [r for r in regs if r.product_model == "OD550"]
    assert len([r for r in od510_regs if r.support_marker != "NOT_SUPPORTED"]) == 4
    assert len([r for r in od530_regs if r.support_marker != "NOT_SUPPORTED"]) == 7
    assert len([r for r in od550_regs if r.support_marker != "NOT_SUPPORTED"]) == 8

    pwr = next(r for r in regs if r.address == 30007 and r.product_model == "OD530")
    assert pwr.name == "Output Power"
    assert pwr.register_type == "input"
    assert pwr.data_type == "INT32"
    assert pwr.size_words == 2
    assert pwr.address_end is None
    assert pwr.unit == "kW"
    assert pwr.scale_factor == "0.001"
    assert pwr.support_marker == "Y"

    rst = next(r for r in regs if r.address == 6 and r.product_model == "OD510")
    assert rst.register_type == "coil"
    assert rst.name == "Reset Request"
    assert rst.access_mode == "W"
    assert rst.range_raw == "0/1"

    # Page 3 commands: 2 commands linked to all 3 detected models -> 6
    assert len(cmds) == 6
    start_cmd = next(c for c in cmds if c.command_number == 1 and c.product_model == "OD510")
    assert start_cmd.command_name == "Start drive"
    assert start_cmd.parameters == ["40001 = 1"]
    assert start_cmd.user_notes == "Drive start request accepted"

    # Page 3 data types reference table
    assert len(refs["data_types"]) == 2
    assert refs["data_types"][0] == {
        "data_type": "UINT16",
        "description": "Unsigned 16-bit integer",
        "native_range": None,
        "na_value": None,
        "notes": None,
        "register_length": "1",
    }


def test_parse_pm5xxx_multitable_hierarchy_coils_commands_and_refs(sample_pm5xxx_csv_path: Path):
    regs, cmds, refs, detected_models, warnings = parse_excel_file(sample_pm5xxx_csv_path)

    assert warnings == []
    assert detected_models == ["PM5650", "PM5570", "PM5760"]

    # Hierarchy-only rows (1, 1637, 1669 Reset) MUST NOT produce fake Register_1669 rows!
    assert all(not r.name.startswith("Register_") for r in regs)

    # 2 holding registers (1669, 2016) * 3 models + 1 coil (38416) * 3 models = 9 rows
    assert len(regs) == 9

    fw_pm5760 = next(r for r in regs if r.address == 1669 and r.product_model == "PM5760")
    assert fw_pm5760.name == "Present Firmware Version (DLF Format) X.Y.T"
    assert fw_pm5760.data_type == "UINT16"
    assert fw_pm5760.unit is None  # '---' normalized to None
    assert fw_pm5760.non_volatile is True
    assert fw_pm5760.range_min == "0"
    assert fw_pm5760.range_max == "32767"
    assert fw_pm5760.chapter == "System Setup & Status > Firmware Versions > Reset"
    assert fw_pm5760.enum_or_bitmask == {"0": "Unknown", "1": "Reset command"}

    ps_pm5760 = next(r for r in regs if r.address == 2016 and r.product_model == "PM5760")
    assert ps_pm5760.access_mode == "RWC"
    assert ps_pm5760.support_marker == "O"

    coil = next(r for r in regs if r.register_type == "coil" and r.product_model == "PM5650")
    assert coil.address == 38416
    assert coil.reference_register == 2401
    assert coil.bit_position == 0
    assert coil.extra_fields == {"Publish": "Y"}

    # Command instruction extracted for all 3 models with multi-column parameters
    assert len(cmds) == 3
    assert cmds[0].command_number == 2000
    assert cmds[0].command_tag == "C_BASIC_METER_SETUP"
    assert cmds[0].parameters == [
        "(1) Command Semaphore",
        "(2) Number of Phases",
        "(3) Number of Wires",
    ]
    assert cmds[0].unprotected_allowed is False

    # Reference tables extracted
    assert len(refs["data_types"]) == 1
    assert refs["data_types"][0]["data_type"] == "INT16U"
    assert refs["unit_codes"] == [{"code": 6, "abbreviation": "A", "description": "amperes"}]


def test_parse_gridsense_nx_full_8page_pdf(sample_gridsense_nx_pdf_path: Path):
    regs, cmds, refs, detected_models, low_conf_pages, warnings = parse_pdf_file(
        sample_gridsense_nx_pdf_path, product_model="GridSense NX Series"
    )

    assert low_conf_pages == []
    assert warnings == []
    assert detected_models == [
        "NX110", "NX120", "NX210", "NX220", "NX310",
        "NX320", "NX410", "NX420", "NX510", "NX610",
    ]

    # Holding registers:
    # Page 2 has 18 rows (row 102 Manufacture Date has em-dash on all 10 models -> 0; 17 supported x 10 = 170)
    # Page 3 has 18 rows (17 x 10 + row 1400 on 8 models = 178)
    # Page 4 has 14 rows (1401-1402 x 8 = 16; 1410-1412 x 6 = 18; 9 others x 10 = 90 -> 124) -> total 472 holding
    # Coils (Page 5): 12 x 10 + 3 x 8 = 144 coils
    holding_regs = [r for r in regs if r.register_type == "holding"]
    coils = [r for r in regs if r.register_type == "coil"]
    assert len(holding_regs) == 500
    assert len(coils) == 150
    assert len([r for r in holding_regs if r.support_marker != "NOT_SUPPORTED"]) == 472
    assert len([r for r in coils if r.support_marker != "NOT_SUPPORTED"]) == 144

    # Cross-page hierarchy carry-forward ('Electrical Measurements > Voltage' onto Page 3 1001, 'Power Quality' onto Page 4 1401)
    vb = next(r for r in holding_regs if r.address == 1001 and r.product_model == "NX110")
    assert vb.chapter == "Electrical Measurements > Voltage"
    thd = next(r for r in holding_regs if r.address == 1401 and r.product_model == "NX210")
    assert thd.chapter == "Electrical Measurements > Power Quality"
    assert thd.support_marker == "O"

    alm = next(r for r in holding_regs if r.address == 2000 and r.product_model == "NX110")
    assert alm.data_type == "BITMAP32"
    assert alm.size_words == 2

    # Coils with User Notes and Write access
    rst_coil = next(r for r in coils if r.address == 41 and r.product_model == "NX210")
    assert rst_coil.access_mode == "W"
    assert rst_coil.support_marker == "O"
    assert "Write pulse" in (rst_coil.description or "")

    # Commands: 6 x 10 + 2 x 8 = 76 command-model entries across 8 unique commands
    assert len(cmds) == 76
    preset = next(c for c in cmds if c.command_number == 2100 and c.product_model == "NX210")
    assert preset.command_tag == "C_PRESET_ENERGY"
    assert preset.unprotected_allowed is None  # em-dash normalized to None

    # Reference tables (Page 7 Data Types=11, Units=20; Page 8 References=8)
    assert len(refs["data_types"]) == 11
    assert len(refs["unit_codes"]) == 20
    assert refs["unit_codes"][0] == {"code": 0, "abbreviation": None, "description": "No units"}
    assert len(refs["references"]) == 8
    assert any(item["code"] in ("\u2014", "\u00b7", "-") for item in refs["references"])


def test_rotated_pdf_headers_and_actionable_command_discovery(tmp_path: Path, monkeypatch):
    """Rotated 90-deg PDF table headers parse via PyMuPDF fallback and LLM command fallback discovers real write commands while filtering telemetry/reserved registers."""
    from types import SimpleNamespace
    import httpx
    import pymupdf
    from app.config import get_settings
    from app.services.parsers.base import match_column_field, normalize_data_type
    from app.services.parsers.llm_fallback import extract_commands_via_llm
    from app.services.parsers.pdf_parser import extract_pdf_command_pages_text, parse_pdf_file

    assert match_column_field("Register [1] address") == "address"
    assert match_column_field("Register content description") == "description"
    assert normalize_data_type("Unsigned Integer") == "UINT16"
    assert normalize_data_type("Signed Integer") == "INT16"
    assert normalize_data_type("Unsigned Long") == "UINT32"

    pdf_path = tmp_path / "rotated_trio_like.pdf"
    doc = pymupdf.open()

    def _draw_table_page(page, heading: str, rows_data: list[tuple[str, str, str, str, str]]):
        page.insert_text((40, 25), heading, fontsize=13)
        x_bounds = [40, 95, 145, 340, 440, 550]
        y_top, y_hdr, row_h = 40, 200, 30
        y_bot = y_hdr + row_h * len(rows_data)
        for x in x_bounds:
            page.draw_line((x, y_top), (x, y_bot))
        page.draw_line((x_bounds[0], y_top), (x_bounds[-1], y_top))
        page.draw_line((x_bounds[0], y_hdr), (x_bounds[-1], y_hdr))
        headers = [
            "Register address [1]",
            "Number of registers",
            "Register content description",
            "Unit",
            "Data type",
        ]
        for idx, hdr in enumerate(headers):
            page.insert_text((x_bounds[idx] + 20, y_hdr - 8), hdr, fontsize=8, rotate=90)
        for r_i, row_vals in enumerate(rows_data):
            y0 = y_hdr + r_i * row_h
            y1 = y0 + row_h
            page.draw_line((x_bounds[0], y1), (x_bounds[-1], y1))
            for c_i, val in enumerate(row_vals):
                page.insert_textbox(pymupdf.Rect(x_bounds[c_i] + 3, y0 + 3, x_bounds[c_i + 1] - 3, y1 - 2), val, fontsize=8)

    p1 = doc.new_page()
    _draw_table_page(
        p1,
        "5.1 Holding Registers",
        [
            ("0190", "1", "Dynamic Mode command ramping interval (write commands)", "4s", "Unsigned Integer"),
            ("0205", "1", "Reset PF to 1 (Toggle bit written to 1)", "Decimal", "Signed Integer"),
        ],
    )
    p2 = doc.new_page()
    _draw_table_page(
        p2,
        "5.2 Input Registers",
        [
            ("0132", "2", "Inverter - Daily Energy", "Wh", "Unsigned Long"),
        ],
    )
    doc.save(str(pdf_path))
    doc.close()

    regs, cmds, _, _, low_conf, _ = parse_pdf_file(pdf_path, "TRIO")
    assert cmds == []
    assert low_conf == []
    assert len(regs) == 3
    by_addr = {r.address: r for r in regs}
    assert by_addr[190].register_type == "holding"
    assert by_addr[190].data_type == "UINT16"
    assert by_addr[190].size_words == 1
    assert by_addr[205].data_type == "INT16"
    assert by_addr[132].register_type == "input"
    assert by_addr[132].data_type == "UINT32"
    assert by_addr[132].size_words == 2

    # Register-map-only PDFs with reset/toggle notes must NOT be treated as command tables
    assert extract_pdf_command_pages_text(pdf_path) == {}

    # An explicit Command Interface section IS selected, and LLM prompt instructs strictly not to derive commands from registers
    cmd_pdf_path = tmp_path / "explicit_cmd_map.pdf"
    cmd_doc = pymupdf.open()
    cp = cmd_doc.new_page()
    cp.insert_text(
        (40, 40),
        "Command Interface\n"
        "Command Number | Command Name | Register\n"
        "12 | Reset Peak Demand | 5000\n",
    )
    cmd_doc.save(str(cmd_pdf_path))
    cmd_doc.close()

    cmd_pages = extract_pdf_command_pages_text(cmd_pdf_path)
    assert list(cmd_pages.keys()) == [1]

    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "true")
    get_settings.cache_clear()

    captured_prompts: list[str] = []

    def fake_cmd_post(url, **kwargs):
        captured_prompts.append(kwargs["json"]["messages"][0]["content"])
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"commands": ['
                                '{"command_number": 12, "command_name": "Reset Peak Demand", "command_tag": "CMD_RESET_PEAK", '
                                '"register_type": "holding", "function_code": "16", "register_address": 5000, '
                                '"no_of_registers": 1, "data_type": "UINT16", "access_mode": "W", '
                                '"parameters": ["5000 = Command Code"], "description": "Explicit command interface entry."},'
                                '{"command_number": null, "command_name": "Inverter - Daily Energy", '
                                '"register_type": "input", "register_address": 132, "description": "Read-only register"}'
                                "]}"
                            )
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx, "post", fake_cmd_post)
    try:
        llm_cmds, llm_warns = extract_commands_via_llm(cmd_pages, cmd_pdf_path.name, "TRIO")
        assert llm_warns == []
        assert len(captured_prompts) == 1
        assert "DO NOT derive" in captured_prompts[0]
        assert len(llm_cmds) == 1
        assert llm_cmds[0].command_number == 12
        assert llm_cmds[0].command_name == "Reset Peak Demand"
        assert llm_cmds[0].register_address == 5000
        assert llm_cmds[0].access_mode == "W"
    finally:
        monkeypatch.delenv("LLM_API_KEY", raising=False)
        monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
        get_settings.cache_clear()
