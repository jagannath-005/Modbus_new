from pathlib import Path
import os

from fastapi.testclient import TestClient
import openpyxl
import pymupdf
import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db.session import Base, build_engine, get_db
from app.main import create_app


@pytest.fixture
def sample_excel_path(tmp_path: Path) -> Path:
    """Create a multi-product checked Excel workbook with title rows and reserved entries."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Modbus_Map"

    ws.append(["Schneider Electric Modbus Register Map"])
    ws.append(["Generated for multi-model verification"])
    ws.append(
        [
            "Address",
            "Parameter Name",
            "Description",
            "Data Type",
            "Words",
            "Unit",
            "Scale",
            "Access",
            "Chapter",
            "EM6400_Base",
            "PM2000_BasePlus",
            "PM7000",
        ]
    )
    ws.append(
        [
            3000,
            "Current Phase A",
            "Phase A RMS Current",
            "Float32",
            2,
            "A",
            "1",
            "RO",
            "Basic Measurements",
            "X",
            "✓",
            "Yes",
        ]
    )
    ws.append(
        [
            3020,
            "Voltage L-N Avg",
            "Average Line to Neutral Voltage",
            "Float32",
            2,
            "V",
            "1",
            "R",
            "Basic Measurements",
            "X",
            "",
            "1",
        ]
    )
    ws.append(
        [
            4000,
            "CT Primary Ratio",
            "Current Transformer Primary Setting",
            "UInt16",
            1,
            "A",
            "1",
            "R/W",
            "Device Settings",
            "-",
            "X",
            "X",
        ]
    )
    ws.append(
        [
            4099,
            "Reserved Future Use",
            "Reserved register",
            "UInt16",
            1,
            "",
            "",
            "R",
            "Device Settings",
            "X",
            "X",
            "X",
        ]
    )

    out_path = tmp_path / "multi_product_modbus.xlsx"
    wb.save(out_path)
    return out_path


@pytest.fixture
def sample_pdf_path(tmp_path: Path) -> Path:
    """Create a single-product 2-page PDF containing bordered Modbus register tables."""
    doc = pymupdf.open()

    def draw_table_page(heading: str, rows: list[list[str]]) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((40, 45), heading, fontsize=13)

        col_widths = [65, 130, 75, 45, 45, 55, 115]
        x_start = 40
        y_start = 70
        row_h = 26
        total_w = sum(col_widths)

        for r_idx, row in enumerate(rows):
            y = y_start + r_idx * row_h
            x = x_start
            for c_idx, cell in enumerate(row):
                w = col_widths[c_idx]
                rect = pymupdf.Rect(x, y, x + w, y + row_h)
                page.draw_rect(rect, color=(0, 0, 0), width=0.8)
                page.insert_text((x + 4, y + 17), cell, fontsize=9)
                x += w
            # outer line stability
            page.draw_line((x_start, y), (x_start + total_w, y), width=0.8)

    draw_table_page(
        "Chapter 3: Power Metering Registers",
        [
            ["Address", "Name", "Data Type", "Words", "Unit", "Access", "Description"],
            ["3054", "Active Power Total", "Float32", "2", "kW", "R", "Total active power"],
            ["3060", "Power Factor Total", "Float32", "2", "PF", "R", "Total power factor"],
        ],
    )
    draw_table_page(
        "Chapter 4: Communication Settings",
        [
            ["6000", "Modbus Baud Rate", "UInt16", "1", "bps", "R/W", "Serial baud rate setting"],
            ["6002", "Reserved Block", "UInt16", "1", "-", "R", "Not used"],
        ],
    )

    out_path = tmp_path / "PM7000_register_map.pdf"
    doc.save(out_path)
    doc.close()
    return out_path


@pytest.fixture
def sample_multimodel_pdf_path(tmp_path: Path) -> Path:
    """Create a multi-page, multi-model PDF (input/holding/coil/command/datatype tables)."""
    doc = pymupdf.open()

    def draw_table(
        page: pymupdf.Page,
        y_start: int,
        heading: str,
        rows: list[list[str]],
        col_widths: list[int],
    ) -> int:
        page.insert_text((36, y_start), heading, fontsize=11)
        y = y_start + 12
        row_h = 22
        total_w = sum(col_widths)
        for r_idx, row in enumerate(rows):
            ry = y + r_idx * row_h
            x = 36
            for c_idx, cell in enumerate(row):
                w = col_widths[c_idx]
                rect = pymupdf.Rect(x, ry, x + w, ry + row_h)
                page.draw_rect(rect, color=(0, 0, 0), width=0.7)
                page.insert_text((x + 3, ry + 14), cell, fontsize=7.5)
                x += w
            page.draw_line((36, ry), (36 + total_w, ry), width=0.7)
        return y + len(rows) * row_h

    # Page 1: Communication settings (ignored) + 2. Input register map
    p1 = doc.new_page(width=612, height=792)
    y_after = draw_table(
        p1,
        40,
        "1. Communication settings",
        [
            ["Parameter", "Illustrative value", "Notes"],
            ["Protocol", "Modbus RTU", "RS-485, 2-wire"],
            ["Baud rate", "19200 bit/s", "9600 / 19200 / 38400"],
        ],
        [140, 140, 240],
    )
    draw_table(
        p1,
        y_after + 26,
        "2. Input register map - measurements and status",
        [
            ["Register number", "Data point", "Length registers", "Data type", "Unit", "Scale", "OD510", "OD530", "OD550"],
            ["30001", "Output Frequency", "1", "UINT16", "Hz", "0.01", "Y", "Y", "Y"],
            ["30007", "Output Power", "2", "INT32", "kW", "0.001", "N", "Y", "Y"],
            ["30012", "Heatsink Temp", "1", "INT16", "C", "0.1", "N", "N", "Y"],
        ],
        [68, 95, 65, 55, 38, 38, 42, 42, 42],
    )

    # Page 2: 3. Holding register map + 4. Coil / discrete status map
    p2 = doc.new_page(width=612, height=792)
    y_after = draw_table(
        p2,
        40,
        "3. Holding register map - configuration and commands",
        [
            ["Register number", "Data point", "Length registers", "Data type", "Unit", "Scale", "OD510", "OD530", "OD550"],
            ["40001", "Run Command Word", "1", "UINT16", "bit field", "1", "N", "Y", "Y"],
            ["40002", "Frequency Reference", "1", "UINT16", "Hz", "0.01", "Y", "Y", "Y"],
        ],
        [68, 95, 65, 55, 45, 38, 42, 42, 42],
    )
    draw_table(
        p2,
        y_after + 26,
        "4. Coil / discrete status map",
        [
            ["Reference", "Data point", "Value", "Access", "OD510", "OD530", "OD550", "Description"],
            ["00001", "Drive Ready", "0/1", "R", "Y", "Y", "Y", "1 = drive ready"],
            ["00004", "Warning Active", "0/1", "R", "N", "Y", "Y", "1 = warning active"],
            ["00006", "Reset Request", "0/1", "W", "Y", "Y", "Y", "Write pulse"],
        ],
        [52, 95, 36, 40, 42, 42, 42, 130],
    )

    # Page 3: 5. Command interface + 6. Data type reference
    p3 = doc.new_page(width=612, height=792)
    y_after = draw_table(
        p3,
        40,
        "5. Command interface",
        [
            ["Command code", "Command name", "Parameter / register", "Expected illustrative result"],
            ["1", "Start drive", "40001 = 1", "Drive start request accepted"],
            ["4", "Set frequency reference", "Write target to 40002", "New frequency reference stored"],
        ],
        [75, 115, 130, 180],
    )
    draw_table(
        p3,
        y_after + 26,
        "6. Data type reference",
        [
            ["Data type", "Register length", "Interpretation"],
            ["UINT16", "1", "Unsigned 16-bit integer"],
            ["INT32", "2", "Signed 32-bit integer"],
        ],
        [95, 95, 250],
    )

    out_path = tmp_path / "OD500_Modbus_Reference_RevA.pdf"
    doc.save(out_path)
    doc.close()
    return out_path


@pytest.fixture
def sample_gridsense_nx_pdf_path(tmp_path: Path) -> Path:
    """Build an 8-page workbook-style multi-model PDF matching GridSense_NX_Modbus_Map_Rev_1.0.pdf."""
    doc = pymupdf.open()
    Y10 = ["Y"] * 10
    DASH = "\u2014"
    D10 = [DASH] * 10

    def draw_grid_table(
        page: pymupdf.Page,
        y_start: int,
        heading: str,
        rows: list[list[str]],
        col_widths: list[int],
        row_h: int = 20,
    ) -> int:
        page.insert_text((28, y_start), heading, fontsize=11)
        y = y_start + 10
        total_w = sum(col_widths)
        for r_idx, row in enumerate(rows):
            ry = y + r_idx * row_h
            x = 28
            for c_idx, cell in enumerate(row):
                w = col_widths[c_idx]
                rect = pymupdf.Rect(x, ry, x + w, ry + row_h)
                page.draw_rect(rect, color=(0, 0, 0), width=0.6)
                for line_i, ln in enumerate((cell or "").splitlines()):
                    page.insert_text((x + 2, ry + 11 + line_i * 9), ln[:48], fontsize=6.5)
                x += w
            page.draw_line((28, ry), (28 + total_w, ry), width=0.6)
        return y + len(rows) * row_h

    # Page 1: Metadata & Key (non-register overview)
    p1 = doc.new_page(width=1100, height=792)
    y1 = draw_grid_table(
        p1,
        40,
        "GridSense NX Series - Modbus Register Map",
        [
            ["VENDOR", "PRODUCT RANGE", "PRODUCT MODEL(S)", "DOCUMENT"],
            ["Northstar Controls", "GridSense NX Series", "NX110..NX610", "GridSense_NX_Modbus_Map_Rev_1.0.pdf"],
        ],
        [180, 200, 320, 260],
    )
    draw_grid_table(
        p1,
        y1 + 24,
        "Model availability key",
        [["Y = standard support", "O = optional support", f"{DASH} = not supported", "R = read | W = write | C = command"]],
        [220, 220, 220, 260],
    )

    reg_header = [
        "Category", "Sub Cat 1", "Sub Cat 2", "Description",
        "NX110", "NX120", "NX210", "NX220", "NX310", "NX320", "NX410", "NX420", "NX510", "NX610",
        "Register", "Units", "Size (16-bit regs)", "Data Type", "Access", "Range", "Default", "NV", "User Notes",
    ]
    reg_widths = [85, 75, 45, 115] + [28] * 10 + [40, 32, 55, 52, 34, 72, 36, 22, 65]

    # Page 2
    p2 = doc.new_page(width=1100, height=792)
    draw_grid_table(
        p2,
        36,
        "1. Register List",
        [
            reg_header,
            ["Device Setup & Status", "", "", "DEVICE INFORMATION", *Y10, "1", "---", "---", "---", "---", "---", "---", "Y", ""],
            ["", "Product Identity", "", "Product Name", *Y10, "10", "---", "16", "UTF8", "R", "0-16 bytes", '""', "Y", ""],
            ["", "", "", "Model Identifier", *Y10, "26", "---", "16", "UTF8", "R", "0-16 bytes", '""', "Y", ""],
            ["", "", "", "Manufacturer Name", *Y10, "42", "---", "20", "UTF8", "R", "0-20 bytes", '""', "Y", ""],
            ["", "", "", "Product Code", *Y10, "62", "---", "1", "UINT16", "R", "0-65535", "0", "Y", ""],
            ["", "Manufacturing Data", "", "Serial Number", *Y10, "100", "---", "2", "UINT32", "R", "0-4,294,967,295", "0", "Y", ""],
            ["", "", "", "Manufacture Date", *D10, "102", "---", "4", "DATETIME", "R", "2000-2127", "N/A", "Y", ""],
            ["", "Firmware", "", "Firmware Version - Major", *Y10, "140", "---", "1", "UINT16", "R", "0-255", "1", "Y", ""],
            ["", "", "", "Firmware Version - Minor", *Y10, "141", "---", "1", "UINT16", "R", "0-999", "0", "Y", ""],
            ["", "", "", "Firmware Build", *Y10, "142", "---", "1", "UINT16", "R", "0-65535", "100", "Y", ""],
            ["", "", "", "Bootloader Version", "O", "O", "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "143", "---", "1", "UINT16", "R", "0-65535", "1", "Y", ""],
            ["", "Communication Setup", "", "Modbus Device Address", *Y10, "200", "---", "1", "UINT16", "RW", "1-247", "1", "Y", ""],
            ["", "", "", "Baud Rate Selection", *Y10, "201", "---", "1", "ENUM16", "RW", "0-4", "2", "Y", ""],
            ["", "", "", "Parity Selection", *Y10, "202", "---", "1", "ENUM16", "RW", "0-2", "1", "Y", ""],
            ["", "", "", "Stop Bits", *Y10, "203", "---", "1", "ENUM16", "RW", "1-2", "1", "Y", ""],
            ["", "Measurement Setup", "", "Nominal System Frequency", *Y10, "300", "Hz", "1", "UINT16", "RW", "45-65 Hz", "50", "Y", ""],
            ["", "", "", "Wiring Configuration", *Y10, "301", "---", "1", "ENUM16", "RW", "0-5", "3", "Y", ""],
            ["Electrical Measurements", "Voltage", "", "Phase A-N Voltage", *Y10, "1000", "V", "1", "UINT16", "R", "0-690.0 V", "0", "Y", ""],
        ],
        reg_widths,
    )

    # Page 3: continued
    p3 = doc.new_page(width=1100, height=792)
    draw_grid_table(
        p3,
        36,
        "1. Register List \u2014 continued",
        [
            reg_header,
            ["", "", "", "Phase B-N Voltage", *Y10, "1001", "V", "1", "UINT16", "R", "0-690.0 V", "0", "Y", ""],
            ["", "", "", "Phase C-N Voltage", *Y10, "1002", "V", "1", "UINT16", "R", "0-690.0 V", "0", "Y", ""],
            ["", "", "", "Average Phase Voltage", *Y10, "1003", "V", "1", "UINT16", "R", "0-690.0 V", "0", "Y", ""],
            ["", "", "", "Phase A-B Voltage", *Y10, "1004", "V", "1", "UINT16", "R", "0-1200.0 V", "0", "Y", ""],
            ["", "", "", "Phase B-C Voltage", *Y10, "1005", "V", "1", "UINT16", "R", "0-1200.0 V", "0", "Y", ""],
            ["", "", "", "Phase C-A Voltage", *Y10, "1006", "V", "1", "UINT16", "R", "0-1200.0 V", "0", "Y", ""],
            ["", "Current", "", "Phase A Current", *Y10, "1100", "A", "1", "UINT16", "R", "0-9999.9 A", "0", "Y", ""],
            ["", "", "", "Phase B Current", *Y10, "1101", "A", "1", "UINT16", "R", "0-9999.9 A", "0", "Y", ""],
            ["", "", "", "Phase C Current", *Y10, "1102", "A", "1", "UINT16", "R", "0-9999.9 A", "0", "Y", ""],
            ["", "", "", "Neutral Current", "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "Y", "Y", "1103", "A", "1", "UINT16", "R", "0-9999.9 A", "0", "Y", ""],
            ["", "Power", "", "Total Active Power", *Y10, "1200", "kW", "2", "INT32", "R", "Signed 32-bit", "0", "Y", ""],
            ["", "", "", "Total Reactive Power", *Y10, "1202", "kvar", "2", "INT32", "R", "Signed 32-bit", "0", "Y", ""],
            ["", "", "", "Total Apparent Power", *Y10, "1204", "kVA", "2", "UINT32", "R", "0-4,294,967,295", "0", "Y", ""],
            ["", "", "", "Total Power Factor", *Y10, "1206", "---", "1", "INT16", "R", "-1.000 to +1.000", "0", "Y", ""],
            ["", "Frequency", "", "System Frequency", *Y10, "1250", "Hz", "1", "UINT16", "R", "45.00-65.00 Hz", "0", "Y", ""],
            ["", "Energy", "", "Active Energy Import", "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "Y", "Y", "1300", "kWh", "4", "UINT64", "R", "0-UINT64", "0", "Y", ""],
            ["", "", "", "Active Energy Export", "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "Y", "Y", "1304", "kWh", "4", "UINT64", "R", "0-UINT64", "0", "Y", ""],
            ["", "Power Quality", "", "Voltage THD Phase A", DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "1400", "%", "1", "UINT16", "R", "0-100.0 %", "0", "Y", ""],
        ],
        reg_widths,
    )

    # Page 4: continued
    p4 = doc.new_page(width=1100, height=792)
    draw_grid_table(
        p4,
        36,
        "1. Register List \u2014 continued",
        [
            reg_header,
            ["", "", "", "Voltage THD Phase B", DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "1401", "%", "1", "UINT16", "R", "0-100.0 %", "0", "Y", ""],
            ["", "", "", "Voltage THD Phase C", DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "1402", "%", "1", "UINT16", "R", "0-100.0 %", "0", "Y", ""],
            ["", "", "", "Current THD Phase A", DASH, DASH, DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "1410", "%", "1", "UINT16", "R", "0-100.0 %", "0", "Y", ""],
            ["", "", "", "Current THD Phase B", DASH, DASH, DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "1411", "%", "1", "UINT16", "R", "0-100.0 %", "0", "Y", ""],
            ["", "", "", "Current THD Phase C", DASH, DASH, DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "1412", "%", "1", "UINT16", "R", "0-100.0 %", "0", "Y", ""],
            ["Alarms & Events", "Alarm Status", "", "Active Alarm Bitmap", *Y10, "2000", "---", "2", "BITMAP32", "R", "Bit field", "0", "Y", ""],
            ["", "", "", "Last Active Alarm Code", *Y10, "2002", "code", "1", "UINT16", "R", "0-65535", "0", "Y", ""],
            ["", "", "", "Alarm Event Counter", "O", "O", "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "2003", "count", "2", "UINT32", "R", "0-UINT32", "0", "Y", ""],
            ["", "Thresholds", "", "Overvoltage Threshold", *Y10, "2100", "V", "1", "UINT16", "RW", "0-690.0 V", "2640", "Y", ""],
            ["", "", "", "Undervoltage Threshold", *Y10, "2101", "V", "1", "UINT16", "RW", "0-690.0 V", "1800", "Y", ""],
            ["", "", "", "Overcurrent Threshold", *Y10, "2102", "A", "1", "UINT16", "RW", "0-9999.9 A", "5000", "Y", ""],
            ["Diagnostics", "Counters", "", "Power-up Counter", *Y10, "3000", "count", "2", "UINT32", "R", "0-UINT32", "0", "Y", ""],
            ["", "", "", "Communication Error Counter", *Y10, "3002", "count", "2", "UINT32", "R", "0-UINT32", "0", "Y", ""],
            ["", "", "", "Watchdog Reset Counter", "O", "O", "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "3004", "count", "2", "UINT32", "R", "0-UINT32", "0", "Y", ""],
        ],
        reg_widths,
    )

    # Page 5: Coils
    p5 = doc.new_page(width=1100, height=792)
    coil_widths = [95, 80, 45, 155] + [30] * 10 + [40, 42, 230]
    draw_grid_table(
        p5,
        36,
        "2. Coils",
        [
            ["Category", "Sub Cat 1", "Sub Cat 2", "Description", "NX110", "NX120", "NX210", "NX220", "NX310", "NX320", "NX410", "NX420", "NX510", "NX610", "Coil", "Access", "User Notes"],
            ["Digital Inputs", "Status", "", "Digital Input 1 State", *Y10, "1", "R", ""],
            ["", "", "", "Digital Input 2 State", *Y10, "2", "R", ""],
            ["", "", "", "Digital Input 3 State", *Y10, "3", "R", ""],
            ["", "", "", "Digital Input 4 State", DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "4", "R", ""],
            ["", "Validity", "", "Digital Input 1 Validity", *Y10, "11", "R", ""],
            ["", "", "", "Digital Input 2 Validity", *Y10, "12", "R", ""],
            ["", "", "", "Digital Input 3 Validity", *Y10, "13", "R", ""],
            ["Digital Outputs", "Status", "", "Relay Output 1 State", *Y10, "21", "RW", ""],
            ["", "", "", "Relay Output 2 State", DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "22", "RW", ""],
            ["Drive / Meter Status", "Operating State", "", "Device Ready", *Y10, "31", "R", ""],
            ["", "", "", "Measurement Active", *Y10, "32", "R", ""],
            ["", "", "", "Alarm Active", *Y10, "33", "R", ""],
            ["", "", "", "Communication Healthy", *Y10, "34", "R", ""],
            ["Control", "Requests", "", "Reset Energy Counter Request", DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "41", "W", "Write pulse; device clears request"],
            ["", "", "", "Alarm Acknowledge Request", *Y10, "42", "W", "Write 1 to acknowledge active alarm"],
        ],
        coil_widths,
    )

    # Page 6: Commands
    p6 = doc.new_page(width=1100, height=792)
    cmd_widths = [85, 135, 72, 125] + [28] * 10 + [145, 135, 55]
    draw_grid_table(
        p6,
        36,
        "3. Commands",
        [
            ["Subsystem", "Command Name", "Command Number", "Command Tag", "NX110", "NX120", "NX210", "NX220", "NX310", "NX320", "NX410", "NX420", "NX510", "NX610", "Parameters", "User Notes", "Unprotected"],
            ["SYSTEM", "Device Soft Reset", "1000", "C_DEVICE_SOFT_RESET", *Y10, "(1) Command semaphore\n(2) Reset mode", "Communication link may drop", DASH],
            ["SYSTEM", "Set Device Clock", "1003", "C_SET_DEVICE_CLOCK", *Y10, "(1) Command semaphore\n(2) Year", "Date/time fields must be valid", "Y"],
            ["METERING", "Measurement Configuration", "2000", "C_MEASUREMENT_CONFIG", *Y10, "(1) Command semaphore\n(2) Wiring mode", "Changes affect measurements", "Y"],
            ["METERING", "Reset Demand Values", "2002", "C_RESET_DEMAND", *Y10, "(1) Command semaphore\n(2) Demand group ID", "Resets selected demand group", "Y"],
            ["ENERGY", "Preset Energy Counter", "2100", "C_PRESET_ENERGY", DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "(1) Command semaphore\n(2-5) Energy value", "Advanced models only", DASH],
            ["ALARMS", "Clear Alarm History", "3000", "C_CLEAR_ALARM_HISTORY", DASH, DASH, "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "(1) Command semaphore\n(2) Confirmation code", "Clears stored alarm history", DASH],
            ["COMMUNICATIONS", "Restore Communication Defaults", "4000", "C_RESTORE_COMM_DEFAULTS", *Y10, "(1) Command semaphore", "Default serial settings", "Y"],
            ["DIAGNOSTICS", "Clear Diagnostic Counters", "5000", "C_CLEAR_DIAGNOSTICS", "O", "O", "O", "O", "Y", "Y", "Y", "Y", "Y", "Y", "(1) Command semaphore\n(2) Counter bitmap", "Only selected counters", DASH],
        ],
        cmd_widths,
        row_h=28,
    )

    # Page 7: 4. Data Types + 5. Units Codes
    p7 = doc.new_page(width=1100, height=792)
    y_dt = draw_grid_table(
        p7,
        36,
        "4. Data Types",
        [
            ["Data Type", "Description", "Native Range", "N/A Value", "Notes"],
            ["UTF8", "Alphanumeric string", "Variable length", "0x00", "Encoded in UTF-8"],
            ["INT16", "Signed integer, 16 bits", "-32,768 to 32,767", "0x8000", "Two's-complement"],
            ["UINT16", "Unsigned integer, 16 bits", "0 to 65,535", "0xFFFF", "Unsigned 16-bit value"],
            ["INT32", "Signed integer, 32 bits", "-2,147,483,648 to 2,147,483,647", "0x80000000", "Two consecutive 16-bit registers"],
            ["UINT32", "Unsigned integer, 32 bits", "0 to 4,294,967,295", "0xFFFFFFFF", "Two consecutive 16-bit registers"],
            ["INT64", "Signed integer, 64 bits", "Signed 64-bit range", "0x8000000000000000", "Four consecutive 16-bit registers"],
            ["UINT64", "Unsigned integer, 64 bits", "0 to 18,446,744,073,709,551,615", "All bits set", "Four consecutive 16-bit registers"],
            ["FLOAT32", "IEEE-754 floating point, 32 bits", "+/-3.4e38", "0x7FC00000", "Confirm word order"],
            ["BITMAP32", "32-bit status bitmap", "Bit field", "0x80000000", "Bit flags"],
            ["DATETIME", "Date and time", "2000-01-01 to 2127-12-31", "0xFFFFFFFFFFFFFFFF", "Four 16-bit words"],
            ["ENUM16", "Enumerated value", "0 to 65,535", "0xFFFF", "Enumerated codes"],
        ],
        [90, 170, 190, 140, 260],
        row_h=17,
    )
    draw_grid_table(
        p7,
        y_dt + 20,
        "5. Units Codes",
        [
            ["Code", "Abbreviation", "Description"],
            ["0", DASH, "No units"],
            ["1", "%", "Percentage"],
            ["2", "C", "Degrees Celsius"],
            ["3", "F", "Degrees Fahrenheit"],
            ["4", "Hz", "Hertz"],
            ["5", "A", "Amperes"],
            ["6", "V", "Volts"],
            ["7", "kV", "Kilovolts"],
            ["8", "W", "Watts"],
            ["9", "kW", "Kilowatts"],
            ["10", "kWh", "Kilowatt-hours"],
            ["11", "var", "Reactive power"],
            ["12", "kvar", "Kilovars"],
            ["13", "VA", "Apparent power"],
            ["14", "kVA", "Kilovolt-amperes"],
            ["15", "rpm", "Revolutions per minute"],
            ["16", "s", "Seconds"],
            ["17", "h", "Hours"],
            ["18", "count", "Counter value"],
            ["19", "code", "Enumerated code"],
        ],
        [90, 140, 320],
        row_h=16,
    )

    # Page 8: 6. References & Interpretation
    p8 = doc.new_page(width=1100, height=792)
    draw_grid_table(
        p8,
        36,
        "6. References & Interpretation",
        [
            ["Code", "Meaning"],
            ["Y", "Data item is supported as a standard feature for the model."],
            ["O", "Data item is supported as an optional feature for the model."],
            [DASH, "Data item is not supported or is not applicable for the model."],
            ["R", "Register or point may be read."],
            ["W", "Register or point may be written."],
            ["RW", "Register or point may be read and written."],
            ["C", "Value may only be written through the command interface."],
            ["NV", "N/A value indicator; consult the data type and point definition."],
        ],
        [120, 620],
    )

    out_path = tmp_path / "GridSense_NX_Modbus_Map_Rev_1.0.pdf"
    doc.save(out_path)
    doc.close()
    return out_path


@pytest.fixture
def sample_pm5xxx_csv_path(tmp_path: Path) -> Path:
    """Create a realistic Schneider PM5xxx multi-table CSV with hierarchy, coils, commands, and refs."""
    import csv

    rows = [
        ["", "Rev", "Date", "REVISION"],
        ["", "", "", "PM5650", "PM5570", "PM5760", "Remarks"],
        ["", "1.1", "2020-03-03", "2.10.1", "3.1.0", "3.1.1", "Initial"],
        [
            "Category",
            "Sub Cat 1",
            "Sub Cat 2",
            "Description",
            "PM5650",
            "PM5570",
            "PM5760",
            "",
            "Register",
            "Units",
            "Size\n(INT16)",
            "Data Type",
            "Access",
            "Range",
            "Default",
            "NV",
            "User Notes",
        ],
        ["System Setup & Status", "", "", "", "Y", "Y", "Y", "", "1", "---", "", "---", "---", "---", "---", "---", ""],
        ["", "Firmware Versions", "", "", "Y", "Y", "Y", "", "1637", "---", "", "---", "---", "---", "---", "---", ""],
        ["", "", "Reset", "", "Y", "Y", "Y", "", "1669", "---", "", "---", "---", "---", "---", "---", ""],
        [
            "",
            "",
            "",
            "Present Firmware Version (DLF Format) X.Y.T",
            "Y",
            "Y",
            "Y",
            "",
            "1669",
            "---",
            "1",
            "INT16U",
            "R",
            "0 – 32,767",
            "0",
            "Y",
            "0 = Unknown\n1 = Reset command",
        ],
        [
            "",
            "Metering Setup",
            "Power System",
            "Power System Configuration",
            "Y",
            "Y",
            "O",
            "",
            "2016",
            "---",
            "1",
            "INT16U",
            "RWC",
            "0 – 13",
            "11",
            "Y",
            "0 = 1ph\n11 = 3ph 4w Wye Grounded",
        ],
        [
            "Category",
            "Sub Cat 1",
            "Sub Cat 2",
            "Description\nAccess Via Function Code 0x01 and 0x02",
            "PM5650",
            "PM5570",
            "PM5760",
            "",
            "Reference Register",
            "Bit",
            "Coil",
            "Publish",
        ],
        ["Digital IO Status", "", "", "", "Y", "Y", "Y", "", "", "", "", "Y"],
        ["", "", "", "Base Unit Digital Input 1", "Y", "Y", "Y", "", "2401", "0", "38416", "Y"],
        [
            "Subsystem",
            "Command Name",
            "Command\nNumber",
            "Command Tag",
            "PM5650",
            "PM5570",
            "PM5760",
            "",
            "Parameters",
            "",
            "User Notes",
            "Allowed for Unprotected Command Interface",
        ],
        [
            "METERING (2000-2999)",
            "Basic Meter Setup",
            "2000",
            "C_BASIC_METER_SETUP",
            "Y",
            "Y",
            "Y",
            "",
            "(1) Command Semaphore\n(2) Number of Phases",
            "(3) Number of Wires",
            "Setup meter wiring",
            "N",
        ],
        ["Data Type", "Description", "Native Range", "N/A Value", "Notes"],
        ["INT16U", "Unsigned Integer, 16 bits", "0 - 65,535", "0xFFFF", "Standard unsigned"],
        ["Code", "Abbreviation", "Description"],
        ["6", "A", "amperes"],
    ]

    out_path = tmp_path / "pm5xxx_register_list.csv"
    with out_path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(rows)
    return out_path


@pytest.fixture
def test_client(tmp_path: Path, monkeypatch):
    """Provide a FastAPI TestClient wired to an isolated test database and upload dir."""
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    db_url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'test.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
    monkeypatch.setenv("APP_ACCESS_PASSWORD", "")
    get_settings.cache_clear()

    engine = build_engine(db_url)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    app = create_app(target_engine=engine)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield client, TestingSession

    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    get_settings.cache_clear()
