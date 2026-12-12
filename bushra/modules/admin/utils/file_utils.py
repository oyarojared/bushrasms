import os
from io import BytesIO
from secrets import token_hex

from flask import current_app
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.utils import get_column_letter
from PIL import Image
from werkzeug.utils import secure_filename

from .general_utils import allowed_file
from pathlib import Path



def generate_excel_file(headers=[], fields=[], data=[]):
    wb = Workbook()
    ws = wb.active

    # ---- HEADER SECTION ---- #
    for col, header in enumerate(headers, start=1):
        c = ws.cell(row=1, column=col, value=header)
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center")

    # ---- BODY SECTION ---- #
    row = 1
    for d in data:
        row += 1
        for col, field in enumerate(fields, start=1):
            value = getattr(d, field, "")

            # Format dates
            if hasattr(value, "strftime"):
                value = value.strftime("%Y-%m-%d")

            # ---- EXCEL INJECTION PROTECTION (ADDED) ---- #
            if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
                value = f"'{value}"
            # ------------------------------------------- #

            cell = ws.cell(row=row, column=col, value=value)

            # center content of specific cells.
            centered_fields = [
                "admission_number", "kcpe_year", "gender",
                "kcpe_marks", "staff_id", "id_no",
                "employer", "tsc_no"
            ]
            if field in centered_fields:
                cell.alignment = Alignment(horizontal="center")

    # AUTO-WIDTH
    for col in ws.columns:
        col_letter = get_column_letter(col[0].column)
        max_len = max(len(str(c.value)) for c in col if c.value)
        ws.column_dimensions[col_letter].width = max(15, min(max_len + 2, 50))

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output


CLASS_LIST_COLUMNS = [
    ("admission_number", "ADM NO"),
    ("fullname", "FULLNAME"),
    ("gender", "GENDER"),
    ("knec_assessment_no", "ASSESSMENT NO"),
    ("parent_phone", "PHONE"),
    ("parent_fullname", "PARENT NAME"),
    ("dob", "DOB"),
    ("date_of_admission", "DATE OF ADMISSION"),
    ("boarding_status", "BOARDING STATUS"),
    ("birth_cert_no", "BIRTH CERT NO"),
    ("nemis_number", "NEMIS NO"),
    ("pathway", "PATHWAY"),
    ("kcpe_marks", "KCPE"),
    ("kcpe_index_no", "KCPE INDEX NO"),
    ("kcpe_year", "KCPE YEAR"),
]


def generate_class_list_excel(school_name, grade_name, stream, students, year=None):
    """A plain class register: school and class above the table, phone kept as text."""
    wb = Workbook()
    ws = wb.active
    ws.title = _sheet_title(grade_name, stream)
    font_name = "Calibri"
    title_font = Font(name=font_name, bold=True, size=16)
    class_font = Font(name=font_name, size=12)
    header_font = Font(name=font_name, bold=True, size=11)
    body_font = Font(name=font_name, size=11)
    thin = Border(
        left=Side(style="thin", color="BFBFBF"),
        right=Side(style="thin", color="BFBFBF"),
        top=Side(style="thin", color="BFBFBF"),
        bottom=Side(style="thin", color="BFBFBF"),
    )
    columns = CLASS_LIST_COLUMNS
    width = len(columns)
    phone_column = next(
        index for index, (field, _header) in enumerate(columns, start=1) if field == "parent_phone"
    )

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=width)
    school = ws.cell(1, 1, (school_name or "").strip())
    school.font = title_font
    school.alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 24

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=width)
    class_line = ws.cell(2, 1, _class_line(grade_name, stream, year))
    class_line.font = class_font
    class_line.alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[2].height = 18
    ws.row_dimensions[3].height = 8

    header_row = 4
    for col, (_field, header) in enumerate(columns, start=1):
        cell = ws.cell(header_row, col, header)
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin
    ws.row_dimensions[header_row].height = 20
    if students:
        last_data = header_row + len(students)
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(width)}{last_data}"
    ws.freeze_panes = f"A{header_row + 1}"

    from ..services.parents import display_phone

    centered = {
        "admission_number",
        "gender",
        "kcpe_marks",
        "kcpe_year",
        "dob",
        "date_of_admission",
    }
    for offset, student in enumerate(students, start=1):
        excel_row = header_row + offset
        for col, (field, _header) in enumerate(columns, start=1):
            value = getattr(student, field, "")
            if hasattr(value, "strftime"):
                value = value.strftime("%Y-%m-%d")
            elif value is None:
                value = ""
            if field == "parent_phone":
                shown = display_phone(value)
                value = shown if shown else ("" if value in (None, "") else str(value).strip())
            elif isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
                value = f"'{value}"
            cell = ws.cell(excel_row, col, value if value != "" else None)
            cell.font = body_font
            cell.border = thin
            cell.alignment = Alignment(
                horizontal="center" if field in centered else "left",
                vertical="center",
            )
            if field == "parent_phone":
                cell.number_format = "@"
                cell.value = value

    last_text_row = header_row + max(len(students), 1) + 40
    for excel_row in range(header_row + 1, last_text_row + 1):
        cell = ws.cell(excel_row, phone_column)
        cell.number_format = "@"
        if cell.font is None or cell.font.name != font_name:
            cell.font = body_font

    widths = {
        "ADM NO": 12,
        "FULLNAME": 28,
        "GENDER": 12,
        "ASSESSMENT NO": 18,
        "PHONE": 16,
        "PARENT NAME": 24,
        "DOB": 14,
        "DATE OF ADMISSION": 20,
        "BOARDING STATUS": 18,
        "BIRTH CERT NO": 18,
        "NEMIS NO": 16,
        "PATHWAY": 18,
        "KCPE": 10,
        "KCPE INDEX NO": 16,
        "KCPE YEAR": 12,
    }
    for col, (_field, header) in enumerate(columns, start=1):
        ws.column_dimensions[get_column_letter(col)].width = widths.get(header, 16)

    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.horizontalCentered = True
    ws.print_title_rows = f"1:{header_row}"
    ws.page_margins.left = 0.5
    ws.page_margins.right = 0.5
    ws.page_margins.top = 0.6
    ws.page_margins.bottom = 0.5
    ws.oddFooter.center.text = "Page &P of &N"
    ws.oddFooter.center.font = font_name
    ws.oddFooter.center.size = 9

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output


def _class_line(grade_name, stream, year):
    parts = [part.strip() for part in (grade_name, stream) if part and str(part).strip()]
    if year:
        parts.append(str(year))
    return " · ".join(parts)


def _sheet_title(grade_name, stream):
    raw = " ".join(part for part in (grade_name, stream) if part and str(part).strip())
    cleaned = "".join(ch if ch not in "[]:*?/\\" else " " for ch in raw).strip()
    return (cleaned or "Class list")[:31]


def preprocess_image(uploaded_img, size=(200, 200)):
    if not uploaded_img:
        return None

    filename = secure_filename(uploaded_img.filename)
    _, ext = os.path.splitext(filename)

    if not allowed_file(filename):
        raise ValueError("Unsupported image format")

    new_name = f"{token_hex(16)}{ext.lower()}"

    base = Path(current_app.root_path).parent.parent.parent
    folder = base / "uploads" / "passports"
    folder.mkdir(parents=True, exist_ok=True)

    try:
        img = Image.open(uploaded_img).convert("RGB")
        img.thumbnail(size)
        img.save(folder / new_name, quality=95)
    except Exception as e:
        raise ValueError("Invalid image file") from e

    return new_name