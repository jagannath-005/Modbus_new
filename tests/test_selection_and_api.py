from pathlib import Path
from types import SimpleNamespace

import httpx
from sqlalchemy import select

from app.config import get_settings
from app.db.models import AcceptedRegister, Product, ProductRange, Register, RejectedRegister, Vendor


def test_preview_and_commit_excel_and_pdf_flow(
    test_client, sample_excel_path: Path, sample_pdf_path: Path
):
    client, TestingSession = test_client

    # 1. Health check & UI index
    health_resp = client.get("/api/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["status"] == "ok"

    ui_resp = client.get("/")
    assert ui_resp.status_code == 200
    assert "Modbus Register" in ui_resp.text

    # 2. Upload complete Excel + complete PDF -> complete rows auto-saved, reserved auto-rejected
    with sample_excel_path.open("rb") as fx, sample_pdf_path.open("rb") as fp:
        preview_resp = client.post(
            "/api/ingest/preview",
            data={
                "vendor": "Schneider Electric",
                "range_name": "PowerLogic",
                "models": "EM6400_Base, PM2000_BasePlus, PM7000",
            },
            files=[
                (
                    "files",
                    (
                        sample_excel_path.name,
                        fx,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ),
                ),
                ("files", (sample_pdf_path.name, fp, "application/pdf")),
            ],
        )

    assert preview_resp.status_code == 200, preview_resp.text
    preview = preview_resp.json()
    assert preview["status"] == "committed"  # 0 pending preview rows -> auto-committed!
    assert preview["total_candidates"] == 16
    assert preview["auto_accepted_registers"] == 10
    assert preview["auto_rejected_registers"] == 6
    assert preview["pending_preview_registers"] == 0
    assert preview["candidates"] == []
    assert len(preview["important_fields_analysis"]) >= 1

    # 3. Verify relational DB state & Accepted / Rejected subtables immediately without calling /commit
    products_resp = client.get("/api/products")
    assert products_resp.status_code == 200
    products = {p["model_name"]: p for p in products_resp.json()}
    assert set(products.keys()) == {"EM6400_Base", "PM2000_BasePlus", "PM7000"}

    assert products["EM6400_Base"]["accepted_register_count"] == 2  # 3000, 3020
    assert products["EM6400_Base"]["rejected_register_count"] == 2  # 4099 reserved + 4000 not supported
    assert products["PM2000_BasePlus"]["accepted_register_count"] == 2  # 3000, 4000
    assert products["PM2000_BasePlus"]["rejected_register_count"] == 2  # 4099 reserved + 3020 not supported
    assert products["PM7000"]["accepted_register_count"] == 6
    assert products["PM7000"]["rejected_register_count"] == 2  # 4099 + 6002 reserved

    pm7_id = products["PM7000"]["product_id"]
    pm7_acc = client.get(
        f"/api/products/{pm7_id}/registers",
        params={"review_status": "accepted"},
    ).json()
    pm7_rej = client.get(
        f"/api/products/{pm7_id}/registers",
        params={"review_status": "rejected"},
    ).json()
    assert len(pm7_acc) == 6
    assert sorted(r["address"] for r in pm7_rej) == [4099, 6002]

    # Move one accepted register to Rejected table and back
    reg_3020 = next(r for r in pm7_acc if r["address"] == 3020)
    patch_rej = client.patch(
        f"/api/products/{pm7_id}/registers/{reg_3020['id']}/status",
        json={"review_status": "rejected"},
    )
    assert patch_rej.status_code == 200
    assert len(client.get(f"/api/products/{pm7_id}/rejected-registers").json()) == 3
    assert len(client.get(f"/api/products/{pm7_id}/accepted-registers").json()) == 5

    patch_acc = client.patch(
        f"/api/products/{pm7_id}/registers/{reg_3020['id']}/status",
        json={"review_status": "accepted"},
    )
    assert patch_acc.status_code == 200
    assert len(client.get(f"/api/products/{pm7_id}/accepted-registers").json()) == 6
    assert len(client.get(f"/api/products/{pm7_id}/rejected-registers").json()) == 2

    with TestingSession() as db:
        assert db.scalar(select(Vendor)) is not None
        assert db.scalar(select(ProductRange)) is not None
        assert len(db.scalars(select(Product)).all()) == 3
        assert len(db.scalars(select(Register)).all()) == 8  # 6 accepted + 2 reserved definitions
        assert len(db.scalars(select(AcceptedRegister)).all()) == 10
        assert len(db.scalars(select(RejectedRegister)).all()) == 6


def test_pm5xxx_end_to_end_commands_coils_and_refs(test_client, sample_pm5xxx_csv_path: Path):
    client, _ = test_client
    with sample_pm5xxx_csv_path.open("rb") as f:
        prev_resp = client.post(
            "/api/ingest/preview",
            data={"vendor": "Schneider Electric", "range_name": "PM5xxx", "models": ""},
            files=[("files", (sample_pm5xxx_csv_path.name, f, "text/csv"))],
        )
    assert prev_resp.status_code == 200, prev_resp.text
    preview = prev_resp.json()
    assert preview["total_candidates"] == 9
    assert preview["auto_accepted_registers"] == 9
    assert preview["total_commands"] == 3
    assert preview["auto_accepted_commands"] == 3
    assert "data_types" in preview["reference_tables"]
    assert "unit_codes" in preview["reference_tables"]

    products = client.get("/api/products").json()
    pm5650 = next(p for p in products if p["model_name"] == "PM5650")
    assert pm5650["accepted_register_count"] == 3
    assert pm5650["command_count"] == 1

    cmds = client.get(f"/api/products/{pm5650['product_id']}/commands").json()
    assert len(cmds) == 1
    assert cmds[0]["command_tag"] == "C_BASIC_METER_SETUP"

    refs = client.get(f"/api/ranges/{pm5650['range_id']}/reference-data").json()
    assert refs["unit_codes"][0]["abbreviation"] == "A"


def test_multimodel_pdf_end_to_end_api(test_client, sample_multimodel_pdf_path: Path):
    client, _ = test_client
    with sample_multimodel_pdf_path.open("rb") as f:
        prev_resp = client.post(
            "/api/ingest/preview",
            data={"vendor": "Orion Electrical", "range_name": "OmegaDrive OD500", "models": ""},
            files=[("files", (sample_multimodel_pdf_path.name, f, "application/pdf"))],
        )
    assert prev_resp.status_code == 200, prev_resp.text
    preview = prev_resp.json()
    assert preview["files"][0]["detected_models"] == ["OD510", "OD530", "OD550"]
    assert preview["auto_accepted_registers"] == 19
    assert preview["auto_accepted_commands"] == 6
    assert len(preview["reference_tables"]["data_types"]) == 2

    products = {p["model_name"]: p for p in client.get("/api/products").json()}
    assert set(products.keys()) == {"OD510", "OD530", "OD550"}
    assert products["OD510"]["accepted_register_count"] == 4
    assert products["OD530"]["accepted_register_count"] == 7
    assert products["OD550"]["accepted_register_count"] == 8
    assert products["OD550"]["command_count"] == 2

    # Delete individual register, command, product, and clear all records
    od510_id = products["OD510"]["product_id"]
    od510_acc_regs = client.get(f"/api/products/{od510_id}/accepted-registers").json()
    od510_cmds = client.get(f"/api/products/{od510_id}/commands").json()

    del_reg = client.delete(f"/api/products/{od510_id}/registers/{od510_acc_regs[0]['id']}")
    assert del_reg.status_code == 200
    assert len(client.get(f"/api/products/{od510_id}/accepted-registers").json()) == 3

    del_cmd = client.delete(f"/api/products/{od510_id}/commands/{od510_cmds[0]['id']}")
    assert del_cmd.status_code == 200
    assert len(client.get(f"/api/products/{od510_id}/commands").json()) == 1

    del_prod = client.delete(f"/api/products/{od510_id}")
    assert del_prod.status_code == 200
    assert {p["model_name"] for p in client.get("/api/products").json()} == {"OD530", "OD550"}

    clear_resp = client.delete("/api/records")
    assert clear_resp.status_code == 200
    assert client.get("/api/products").json() == []


def test_dynamic_extra_columns_and_auto_triage_preview_split(test_client, tmp_path: Path):
    """Complete rows save directly; incomplete rows go to preview then Accepted/Rejected."""
    client, _ = test_client
    custom_csv = tmp_path / "custom_vendor.csv"
    custom_csv.write_text(
        "Register,Point Name,Data Type,Scale,Byte Order,Polling Group\n"
        "40100,Active Energy,UINT32,0.1,Big-Endian,Fast_1s\n"
        "40102,Reactive Energy,INT32,0.1,Big-Endian,Fast_1s\n"
        "40104,Voltage Spike Count,UINT16,1,Big-Endian,Medium_5s\n"
        "40106,Incomplete Sensor,,,Big-Endian,Fast_1s\n"
        "40108,Partial Sensor,UINT16,,,Fast_1s\n"
        "40110,Reserved Block,UINT16,1,Big-Endian,Slow\n",
        encoding="utf-8",
    )

    with custom_csv.open("rb") as f:
        prev = client.post(
            "/api/ingest/preview",
            data={"vendor": "Acme", "range_name": "X1", "models": "X100"},
            files=[("files", (custom_csv.name, f, "text/csv"))],
        ).json()

    assert prev["status"] == "staged"
    # Rows 40100, 40102, 40104 have all important fields -> auto-accepted directly!
    assert prev["auto_accepted_registers"] == 3
    # Row 40110 Reserved Block -> auto-rejected directly!
    assert prev["auto_rejected_registers"] == 1
    # Rows 40106, 40108 miss important fields -> staged for preview!
    assert prev["pending_preview_registers"] == 2
    assert sorted(c["address"] for c in prev["candidates"]) == [40106, 40108]

    # Verify auto-accepted & auto-rejected are already in PostgreSQL BEFORE commit
    prod = client.get("/api/products").json()[0]
    assert prod["accepted_register_count"] == 3
    assert prod["rejected_register_count"] == 1
    saved_40100 = client.get(
        f"/api/products/{prod['product_id']}/registers",
        params={"review_status": "accepted"},
    ).json()[0]
    assert saved_40100["extra_fields"] == {"Byte Order": "Big-Endian", "Polling Group": "Fast_1s"}

    # Clearing old saved DB records while a preview is staged preserves the staged preview job
    assert client.delete("/api/records").status_code == 200

    # User accepts 40106 and rejects 40108 during preview commit
    c_40106 = next(c for c in prev["candidates"] if c["address"] == 40106)
    c_40108 = next(c for c in prev["candidates"] if c["address"] == 40108)
    commit_resp = client.post(
        f"/api/ingest/commit/{prev['job_id']}",
        json={
            "decisions": [
                {"candidate_id": c_40106["candidate_id"], "is_selected": True},
                {"candidate_id": c_40108["candidate_id"], "is_selected": False},
            ]
        },
    )
    assert commit_resp.status_code == 200, commit_resp.text

    acc_after = client.get(
        f"/api/products/{prod['product_id']}/registers", params={"review_status": "accepted"}
    ).json()
    rej_after = client.get(
        f"/api/products/{prod['product_id']}/registers", params={"review_status": "rejected"}
    ).json()
    assert [r["address"] for r in acc_after] == [40106]
    assert [r["address"] for r in rej_after] == [40108]


def test_llm_important_field_analyzer_selection(test_client, tmp_path: Path, monkeypatch):
    """When LLM_API_KEY is configured, important fields come dynamically from LLM schema analysis."""
    client, _ = test_client
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    get_settings.cache_clear()

    def fake_post(url, **kwargs):
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"important_fields": ["address", "name", "scale_factor"], '
                                '"rationale": "Scale factor is critical for unit conversion."}'
                            )
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    try:
        csv_path = tmp_path / "llm_triage.csv"
        csv_path.write_text(
            "Register,Point Name,Scale\n"
            "30001,Frequency,0.01\n"
            "30002,Voltage,\n",
            encoding="utf-8",
        )
        with csv_path.open("rb") as f:
            prev = client.post(
                "/api/ingest/preview",
                data={"vendor": "TestVendor", "range_name": "R1", "models": "M1"},
                files=[("files", (csv_path.name, f, "text/csv"))],
            ).json()

        assert prev["important_fields_analysis"][0]["analysis_method"] == "llm"
        assert prev["important_fields_analysis"][0]["important_fields"] == [
            "address", "name", "scale_factor"
        ]
        assert prev["auto_accepted_registers"] == 1
        assert prev["pending_preview_registers"] == 1
        assert prev["candidates"][0]["address"] == 30002
        assert prev["candidates"][0]["missing_important_fields"] == ["scale_factor"]
    finally:
        monkeypatch.delenv("LLM_API_KEY", raising=False)
        get_settings.cache_clear()


def test_gridsense_nx_pdf_end_to_end_api(test_client, sample_gridsense_nx_pdf_path: Path):
    client, _ = test_client
    with sample_gridsense_nx_pdf_path.open("rb") as f:
        prev = client.post(
            "/api/ingest/preview",
            data={"vendor": "Northstar Controls", "range_name": "GridSense NX Series", "models": ""},
            files=[("files", (sample_gridsense_nx_pdf_path.name, f, "application/pdf"))],
        ).json()

    assert prev["total_candidates"] == 650
    assert prev["auto_accepted_registers"] == 606  # 462 holding + 144 coils complete -> auto-saved!
    assert prev["auto_rejected_registers"] == 34  # unsupported entries across NX110..NX610
    assert prev["pending_preview_registers"] == 10  # 1 DEVICE INFORMATION (no data_type/access/range) x 10 models
    assert prev["auto_accepted_commands"] == 76
    assert set(prev["reference_tables"].keys()) == {"data_types", "unit_codes", "references"}

    # Confirm the 10 pending 'DEVICE INFORMATION' rows as rejected into Rejected subtable
    commit_resp = client.post(
        f"/api/ingest/commit/{prev['job_id']}",
        json={
            "decisions": [
                {"candidate_id": c["candidate_id"], "is_selected": False}
                for c in prev["candidates"]
            ]
        },
    )
    assert commit_resp.status_code == 200, commit_resp.text

    products = {p["model_name"]: p for p in client.get("/api/products").json()}
    assert products["NX110"]["accepted_register_count"] == 54
    assert products["NX110"]["rejected_register_count"] == 11
    assert products["NX110"]["command_count"] == 6
    assert products["NX210"]["accepted_register_count"] == 60
    assert products["NX210"]["rejected_register_count"] == 5
    assert products["NX310"]["accepted_register_count"] == 63
    assert products["NX310"]["rejected_register_count"] == 2


def test_excel_csv_hybrid_llm_header_map_and_auto_triage(test_client, tmp_path: Path, monkeypatch):
    """Unrecognized CSV headers map via 1 LLM call on <=15 rows, parse all rows locally, and auto-accept."""
    client, TestingSession = test_client
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "true")
    get_settings.cache_clear()

    call_payloads: list[str] = []

    def fake_post(url, **kwargs):
        user_msg = kwargs["json"]["messages"][1]["content"]
        call_payloads.append(user_msg)
        sys_msg = kwargs["json"]["messages"][0]["content"]
        if "header row for a Modbus register or coil table" in sys_msg:
            content = (
                '{"table_type": "registers", "header_row_idx": 0, '
                '"field_cols": {"address": 0, "name": 1, "access_mode": 2, "data_type": 3, "unit": 4}, '
                '"product_cols": {}}'
            )
        else:
            content = (
                '{"important_fields": ["address", "name", "data_type", "access_mode"], '
                '"rationale": "Core fields complete."}'
            )
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": content}}]},
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    try:
        rows = ["Slot_Code,Signal_Label,IO_Perm,Format_Spec,Unit_Str"]
        for i in range(60):
            rows.append(f"{40001 + i},Param_{i},R/W,UINT16,V")
        csv_path = tmp_path / "custom_headers.csv"
        csv_path.write_text("\n".join(rows), encoding="utf-8")

        with csv_path.open("rb") as f:
            resp = client.post(
                "/api/ingest/preview",
                data={"vendor": "CustomVendor", "range_name": "R_Custom", "models": "C100"},
                files=[("files", (csv_path.name, f, "text/csv"))],
            )
        assert resp.status_code == 200, resp.text
        prev = resp.json()
        assert prev["auto_accepted_registers"] == 60
        assert prev["pending_preview_registers"] == 0
        # 1 call for header mapping (<=15 rows preview) + 1 call for schema_analyzer = 2 total
        assert len(call_payloads) == 2
        assert "Param_20" not in call_payloads[0]

        with TestingSession() as db:
            assert len(db.scalars(select(AcceptedRegister)).all()) == 60
    finally:
        monkeypatch.delenv("LLM_API_KEY", raising=False)
        monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
        get_settings.cache_clear()


def test_excel_unstructured_llm_fallback_guardrails(tmp_path: Path, monkeypatch):
    """Prose sheets make 0 calls; unstructured numeric sheets chunk at 40 rows capped at 200 rows."""
    import json as py_json
    import openpyxl
    from app.services.parsers.excel_parser import parse_excel_file

    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "true")
    get_settings.cache_clear()

    wb = openpyxl.Workbook()
    ws_prose = wb.active
    ws_prose.title = "Readme"
    ws_prose.append(["Overview", "General engineering documentation"])
    ws_prose.append(["Safety", "Please verify wiring before commissioning"])

    ws_notes = wb.create_sheet("RawNotes")
    for i in range(240):
        ws_notes.append([f"Point {40001 + i} is Airflow_{i} float32 RO"])

    xlsx_path = tmp_path / "unstructured.xlsx"
    wb.save(xlsx_path)

    llm_calls: list[str] = []

    def fake_post(url, **kwargs):
        sys_msg = kwargs["json"]["messages"][0]["content"]
        user_msg = kwargs["json"]["messages"][1]["content"]
        llm_calls.append(user_msg)
        if "header row for a Modbus register or coil table" in sys_msg:
            content = '{"table_type": "none"}'
        else:
            chunk_idx = len(llm_calls) - 1
            base_addr = 40000 + chunk_idx
            content = py_json.dumps({
                "registers": [
                    {
                        "address": base_addr,
                        "name": f"Airflow_{chunk_idx}",
                        "data_type": "float32",
                        "access_mode": "R",
                        "register_type": "holding",
                    }
                ]
            })
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": content}}]},
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    try:
        regs, cmds, refs, models, warns = parse_excel_file(xlsx_path, requested_models=["M_Raw"])
        assert cmds == []
        # Readme prose sheet made 0 calls; RawNotes made 1 header check + 5 chunks (200 rows / 40) = 6 calls
        assert len(llm_calls) == 6
        assert len(regs) == 5
        assert all(r.extraction_method == "llm_fallback" for r in regs)
        assert any("capped at 200" in w for w in warns)
    finally:
        monkeypatch.delenv("LLM_API_KEY", raising=False)
        monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
        get_settings.cache_clear()


def test_support_marker_r_auto_rejected_for_model(test_client, tmp_path: Path):
    """Rows marked 'R' (Reserved) or blank/unsupported for a model route directly to rejected_registers."""
    client, _ = test_client
    csv_path = tmp_path / "pm5110_reserved.csv"
    csv_path.write_text(
        "Description,PM5110_11,PM5310,Register,Data Type,Access,Range\n"
        "Year,Y,Y,1837,INT16U,R,2000 - 2127\n"
        "Day of Week,R,Y,1844,INT16U,R,1 - 7\n"
        "RCM Current I5,,Y,3100,FLOAT32,R,0 - 15000\n",
        encoding="utf-8",
    )
    with csv_path.open("rb") as f:
        resp = client.post(
            "/api/ingest/preview",
            data={"vendor": "Schneider Electric", "range_name": "PM5000", "models": "PM5110_11, PM5310"},
            files=[("files", (csv_path.name, f, "text/csv"))],
        )
    assert resp.status_code == 200, resp.text
    prev = resp.json()
    assert prev["auto_accepted_registers"] == 4  # Year*2 + PM5310 Day of Week + PM5310 RCM Current I5
    assert prev["auto_rejected_registers"] == 2  # PM5110_11 Day of Week ('R') + RCM Current I5 (blank)
    assert prev["pending_preview_registers"] == 0

    products = {p["model_name"]: p for p in client.get("/api/products").json()}
    pm5110_id = products["PM5110_11"]["product_id"]
    pm5310_id = products["PM5310"]["product_id"]

    pm5110_acc = client.get(f"/api/products/{pm5110_id}/accepted-registers").json()
    pm5110_rej = {r["address"]: r for r in client.get(f"/api/products/{pm5110_id}/rejected-registers").json()}
    assert [r["address"] for r in pm5110_acc] == [1837]
    assert sorted(pm5110_rej.keys()) == [1844, 3100]
    assert pm5110_rej[1844]["selection_reason"] == "reserved_for_model"
    assert pm5110_rej[3100]["selection_reason"] == "not_supported_for_model"

    pm5310_acc = client.get(f"/api/products/{pm5310_id}/accepted-registers").json()
    assert sorted(r["address"] for r in pm5310_acc) == [1837, 1844, 3100]


def test_manual_edit_preview_accepted_and_rejected_registers(test_client, tmp_path: Path):
    """Manual edits + destination choice work in Preview, Accepted table, and Rejected table."""
    client, _ = test_client
    csv_path = tmp_path / "manual_edit.csv"
    csv_path.write_text(
        "Description,M1,M2,Register,Data Type,Access,Units,Range\n"
        "Voltage L1,Y,Y,3000,FLOAT32,R,V,0 - 600\n"
        "Voltage L2,Y,Y,3006,FLOAT32,R,V,0 - 600\n"
        "Voltage L3,Y,Y,3008,FLOAT32,R,V,0 - 600\n"
        "Incomplete A,Y,Y,3002,,R,,\n"
        "Incomplete B,Y,Y,3004,,R,,\n",
        encoding="utf-8",
    )
    with csv_path.open("rb") as f:
        prev = client.post(
            "/api/ingest/preview",
            data={"vendor": "EditVendor", "range_name": "R_Edit", "models": "M1, M2"},
            files=[("files", (csv_path.name, f, "text/csv"))],
        ).json()

    assert prev["auto_accepted_registers"] == 6  # Voltage L1..L3 on M1 + M2
    assert prev["pending_preview_registers"] == 4  # Incomplete A & B on M1 + M2

    # Edit M1's Incomplete A and put it in Accepted; put M1's Incomplete B in Rejected
    m1_a = next(c for c in prev["candidates"] if c["product_model"] == "M1" and c["address"] == 3002)
    m1_b = next(c for c in prev["candidates"] if c["product_model"] == "M1" and c["address"] == 3004)
    m2_a = next(c for c in prev["candidates"] if c["product_model"] == "M2" and c["address"] == 3002)
    m2_b = next(c for c in prev["candidates"] if c["product_model"] == "M2" and c["address"] == 3004)

    commit_resp = client.post(
        f"/api/ingest/commit/{prev['job_id']}",
        json={
            "decisions": [
                {
                    "candidate_id": m1_a["candidate_id"],
                    "is_selected": True,
                    "review_status": "accepted",
                    "name": "Edited Frequency",
                    "data_type": "FLOAT32",
                    "unit": "Hz",
                    "range_raw": "45 - 65",
                },
                {
                    "candidate_id": m1_b["candidate_id"],
                    "is_selected": True,  # overridden explicitly to rejected
                    "review_status": "rejected",
                    "name": "Manually Rejected Row",
                },
                {"candidate_id": m2_a["candidate_id"], "is_selected": True, "review_status": "accepted"},
                {"candidate_id": m2_b["candidate_id"], "is_selected": False, "review_status": "rejected"},
            ]
        },
    )
    assert commit_resp.status_code == 200, commit_resp.text

    products = {p["model_name"]: p for p in client.get("/api/products").json()}
    m1_id = products["M1"]["product_id"]
    m2_id = products["M2"]["product_id"]

    m1_acc = {r["address"]: r for r in client.get(f"/api/products/{m1_id}/accepted-registers").json()}
    m1_rej = {r["address"]: r for r in client.get(f"/api/products/{m1_id}/rejected-registers").json()}
    assert m1_acc[3002]["name"] == "Edited Frequency"
    assert m1_acc[3002]["unit"] == "Hz"
    assert m1_acc[3002]["range_min"] == "45"
    assert m1_acc[3002]["range_max"] == "65"
    assert m1_rej[3004]["name"] == "Manually Rejected Row"

    # Edit M1's saved accepted register (3000 Voltage L1): M2's shared Register 3000 MUST remain unchanged
    reg_3000 = m1_acc[3000]
    patch_acc_resp = client.patch(
        f"/api/products/{m1_id}/registers/{reg_3000['id']}",
        json={"name": "Voltage L1 Edited", "unit": "kV", "range_raw": "0 - 10"},
    )
    assert patch_acc_resp.status_code == 200, patch_acc_resp.text
    edited_acc = patch_acc_resp.json()
    assert edited_acc["name"] == "Voltage L1 Edited"
    assert edited_acc["unit"] == "kV"
    assert edited_acc["range_max"] == "10"
    assert edited_acc["review_status"] == "accepted"

    m2_acc = {r["address"]: r for r in client.get(f"/api/products/{m2_id}/accepted-registers").json()}
    assert m2_acc[3000]["name"] == "Voltage L1"
    assert m2_acc[3000]["unit"] == "V"

    # Edit M1's rejected register (3004) and move it directly to accepted_registers
    reg_3004 = m1_rej[3004]
    patch_rej_resp = client.patch(
        f"/api/products/{m1_id}/registers/{reg_3004['id']}",
        json={"name": "Restored Signal", "data_type": "UINT16", "unit": "A", "review_status": "accepted"},
    )
    assert patch_rej_resp.status_code == 200, patch_rej_resp.text
    restored = patch_rej_resp.json()
    assert restored["review_status"] == "accepted"
    assert restored["name"] == "Restored Signal"

    assert len(client.get(f"/api/products/{m1_id}/rejected-registers").json()) == 0
    assert len(client.get(f"/api/products/{m1_id}/accepted-registers").json()) == 5

    ui_html = client.get("/").text
    assert "editModal" in ui_html
    assert "openEditPreviewRegister" in ui_html
    assert "openEditSavedRegister" in ui_html
    assert "setPreviewDestination" in ui_html


def test_normalize_database_url_schemes():
    """Cloud postgres:// and postgresql:// URIs rewrite to psycopg3 while keeping query args intact."""
    from app.db.session import normalize_database_url

    assert (
        normalize_database_url("postgres://u:p@ep-cool.neon.tech/neondb?sslmode=require")
        == "postgresql+psycopg://u:p@ep-cool.neon.tech/neondb?sslmode=require"
    )
    assert (
        normalize_database_url("postgresql://u:p@dpg-123/modbus_registry")
        == "postgresql+psycopg://u:p@dpg-123/modbus_registry"
    )
    assert (
        normalize_database_url("postgresql+psycopg://u:p@localhost:5432/modbus_registry")
        == "postgresql+psycopg://u:p@localhost:5432/modbus_registry"
    )
    assert normalize_database_url("sqlite:///tmp/test.db") == "sqlite:///tmp/test.db"


def test_optional_basic_auth_protection(test_client, monkeypatch):
    """When APP_ACCESS_PASSWORD is set, /api/health stays public and app/API require Basic Auth."""
    import base64

    client, _ = test_client
    monkeypatch.setenv("APP_ACCESS_USERNAME", "modbusadmin")
    monkeypatch.setenv("APP_ACCESS_PASSWORD", "s3cr3t-pass")
    get_settings.cache_clear()
    try:
        # /api/health remains accessible without credentials for Render health probes
        assert client.get("/api/health").status_code == 200

        # Protected UI & API reject missing or invalid credentials
        assert client.get("/").status_code == 401
        assert client.get("/api/products").status_code == 401
        bad_token = base64.b64encode(b"modbusadmin:wrong").decode("ascii")
        assert client.get("/api/products", headers={"Authorization": f"Basic {bad_token}"}).status_code == 401

        # Valid Basic Auth succeeds
        good_token = base64.b64encode(b"modbusadmin:s3cr3t-pass").decode("ascii")
        assert client.get("/", headers={"Authorization": f"Basic {good_token}"}).status_code == 200
        assert client.get("/api/products", headers={"Authorization": f"Basic {good_token}"}).status_code == 200
    finally:
        monkeypatch.setenv("APP_ACCESS_PASSWORD", "")
        get_settings.cache_clear()


def test_async_preview_endpoints(test_client, tmp_path: Path):
    """Async preview stages files immediately, runs in background, and returns PreviewResponse via polling."""
    import time

    client, _ = test_client
    csv_path = tmp_path / "async_sample.csv"
    csv_path.write_text(
        "Description,M1,Register,Data Type,Access,Units,Range\n"
        "Line Voltage,Y,3000,FLOAT32,R,V,0 - 600\n",
        encoding="utf-8",
    )
    with csv_path.open("rb") as f:
        start_resp = client.post(
            "/api/ingest/preview-async",
            data={"vendor": "AsyncVendor", "range_name": "AsyncRange", "models": "M1"},
            files=[("files", (csv_path.name, f, "text/csv"))],
        )
    assert start_resp.status_code == 202, start_resp.text
    job_id = start_resp.json()["job_id"]

    final_payload = None
    for _ in range(40):
        poll_resp = client.get(f"/api/ingest/preview-status/{job_id}")
        assert poll_resp.status_code == 200, poll_resp.text
        body = poll_resp.json()
        if body["status"] == "done":
            final_payload = body["preview"]
            break
        assert body["status"] == "processing"
        time.sleep(0.05)

    assert final_payload is not None
    assert final_payload["auto_accepted_registers"] == 1
    assert client.get(f"/api/ingest/preview-status/{job_id}").status_code == 404
