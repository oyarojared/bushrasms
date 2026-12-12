"""Update learners in a loaded class from the class Excel file.

Admission number finds the learner and is never rewritten. A blank cell
leaves the saved value. A cell with a value replaces that field.
"""

import re
from datetime import date, datetime

from .parents import canonical_parent_phone, display_phone, sync_parent_for_student
from ..utils.general_utils import validate_fullname

HEADER_FIELDS = {
    "adm no": "admission_number",
    "admission number": "admission_number",
    "admission no": "admission_number",
    "adm": "admission_number",
    "adm_number": "admission_number",
    "fullname": "fullname",
    "full name": "fullname",
    "student name": "fullname",
    "name": "fullname",
    "gender": "gender",
    "sex": "gender",
    "dob": "dob",
    "date of birth": "dob",
    "kcpe": "kcpe_marks",
    "kcpe marks": "kcpe_marks",
    "kcpe score": "kcpe_marks",
    "kcpe index no": "kcpe_index_no",
    "kcpe index": "kcpe_index_no",
    "kcpe year": "kcpe_year",
    "parent name": "parent_fullname",
    "parent fullname": "parent_fullname",
    "parent": "parent_fullname",
    "phone": "parent_phone",
    "parent phone": "parent_phone",
    "parent number": "parent_phone",
    "boarding status": "boarding_status",
    "boarding": "boarding_status",
    "birth cert no": "birth_cert_no",
    "birth certificate": "birth_cert_no",
    "nemis no": "nemis_number",
    "nemis": "nemis_number",
    "nemis number": "nemis_number",
    "pathway": "pathway",
    "date of admission": "date_of_admission",
    "assessment no": "knec_assessment_no",
    "assessment number": "knec_assessment_no",
    "knec no": "knec_assessment_no",
    "knec assessment no": "knec_assessment_no",
    "knec assessment number": "knec_assessment_no",
}

GENDERS = {"m": "M", "male": "M", "f": "F", "female": "F"}
BOARDING = {
    "boarding": "Boarding",
    "day scholar": "Day Scholar",
    "day": "Day Scholar",
}
PATHWAYS = {
    "stem": "STEM",
    "social science": "Social Science",
    "arts & sports": "Arts & Sports",
    "arts and sports": "Arts & Sports",
}


class StudentExcelUpdateError(ValueError):
    """The workbook cannot be used as a class update."""


def update_class_from_workbook(students, workbook):
    """Apply the workbook to this class roster. Does not commit."""
    sheet = workbook.active
    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        raise StudentExcelUpdateError("The Excel file is empty.")

    header_offset, columns = _locate_header(rows)
    adm_index = next(
        (index for index, field in columns.items() if field == "admission_number"),
        None,
    )
    if header_offset is None or adm_index is None:
        raise StudentExcelUpdateError(
            "The file needs an Adm No column. Download the class list and fill that file."
        )

    by_adm = {str(student.admission_number): student for student in students}
    updated_ids = set()
    unchanged_ids = set()
    skipped = []
    problems = []
    parents_created = 0

    for row_number, row in enumerate(rows[header_offset + 1 :], start=header_offset + 2):
        if _row_is_blank(row):
            continue
        adm = _admission_key(row[adm_index] if adm_index < len(row) else None)
        if not adm.isdigit():
            problems.append(f"Row {row_number} has no admission number.")
            continue
        student = by_adm.get(adm)
        if student is None:
            skipped.append(adm)
            continue

        changed = False
        phone_to_sync = False
        for index, field in columns.items():
            if field == "admission_number" or index >= len(row) or _is_blank(row[index]):
                continue
            try:
                parsed = _parse_field(field, row[index])
            except StudentExcelUpdateError as error:
                problems.append(f"Row {row_number}, {student.fullname}: {error}")
                continue
            current = getattr(student, field)
            if field == "parent_phone":
                phone_to_sync = True
            if _same(field, current, parsed):
                if field == "parent_phone" and str(current or "") != parsed:
                    setattr(student, field, parsed)
                    changed = True
                continue
            setattr(student, field, parsed)
            changed = True

        if phone_to_sync:
            status = sync_parent_for_student(student)
            if status == "created":
                parents_created += 1
            elif status == "invalid":
                problems.append(
                    f"Row {row_number}, {student.fullname}: the phone number cannot be used for a parent sign-in."
                )
        if changed:
            updated_ids.add(student.id)
            unchanged_ids.discard(student.id)
        elif student.id not in updated_ids:
            unchanged_ids.add(student.id)

    return {
        "updated": len(updated_ids),
        "unchanged": len(unchanged_ids),
        "skipped": skipped,
        "problems": problems,
        "parents_created": parents_created,
    }


def _locate_header(rows):
    """The heading row may sit below the school and class lines."""
    for offset, row in enumerate(rows[:15]):
        columns = _columns(row)
        if "admission_number" in columns.values():
            return offset, columns
    return None, {}


def _columns(header_row):
    found = {}
    used = set()
    for index, header in enumerate(header_row):
        key = re.sub(r"\s+", " ", str(header or "").strip().lower())
        field = HEADER_FIELDS.get(key)
        if field and field not in used:
            found[index] = field
            used.add(field)
    return found


def _row_is_blank(row):
    return all(_is_blank(cell) for cell in row)


def _is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _admission_key(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    text = str(value or "").strip()
    if text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text


def _parse_field(field, value):
    if field == "fullname":
        name = re.sub(r"\s+", " ", str(value).strip())
        if not validate_fullname(name) or len(name) > 40:
            raise StudentExcelUpdateError("the name was left unchanged.")
        return name
    if field == "parent_fullname":
        name = re.sub(r"\s+", " ", str(value).strip())
        if not validate_fullname(name) or len(name) > 100:
            raise StudentExcelUpdateError("the parent name was left unchanged.")
        return name
    if field == "gender":
        gender = GENDERS.get(str(value).strip().lower())
        if gender is None:
            raise StudentExcelUpdateError("gender must be Male or Female.")
        return gender
    if field == "boarding_status":
        boarding = BOARDING.get(str(value).strip().lower())
        if boarding is None:
            raise StudentExcelUpdateError("boarding must be Boarding or Day Scholar.")
        return boarding
    if field == "pathway":
        pathway = PATHWAYS.get(str(value).strip().lower())
        if pathway is None:
            raise StudentExcelUpdateError(
                "pathway must be STEM, Social Science, or Arts & Sports."
            )
        return pathway
    if field in {"dob", "date_of_admission"}:
        return _parse_date(value, field)
    if field in {"kcpe_marks", "kcpe_year"}:
        return _parse_whole_number(value, field)
    if field == "parent_phone":
        phone = display_phone(value)
        if not phone:
            shown = _phone_preview(value)
            raise StudentExcelUpdateError(
                f"{shown} is not a full mobile number, so no parent sign-in was created."
            )
        return phone
    text = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value).strip()
    if isinstance(value, int):
        text = str(value)
    limit = 50
    if len(text) > limit:
        raise StudentExcelUpdateError("that value is too long and was left unchanged.")
    return text


def _phone_preview(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value or "").strip()
    return text or "That phone"


def _parse_date(value, field):
    label = "date of birth" if field == "dob" else "admission date"
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text[:10] if pattern == "%Y-%m-%d" else text, pattern).date()
        except ValueError:
            continue
    raise StudentExcelUpdateError(f"{label} must look like 2012-04-03.")


def _parse_whole_number(value, field):
    label = "KCPE marks" if field == "kcpe_marks" else "KCPE year"
    try:
        number = int(value)
    except (TypeError, ValueError):
        text = str(value).strip()
        if text.endswith(".0") and text[:-2].isdigit():
            number = int(text[:-2])
        else:
            raise StudentExcelUpdateError(f"{label} must be a whole number.")
    if field == "kcpe_marks" and not 0 <= number <= 500:
        raise StudentExcelUpdateError("KCPE marks must be from 0 to 500.")
    if field == "kcpe_year" and not 1980 <= number <= date.today().year:
        raise StudentExcelUpdateError("KCPE year was left unchanged.")
    return number


def _same(field, current, parsed):
    if field == "gender":
        return GENDERS.get(str(current or "").strip().lower()) == parsed
    if field == "parent_phone":
        return canonical_parent_phone(current) == canonical_parent_phone(parsed)
    if field in {"boarding_status", "pathway"}:
        return str(current or "").strip().lower() == str(parsed).strip().lower()
    if field in {"dob", "date_of_admission"}:
        current_date = current.date() if isinstance(current, datetime) else current
        return current_date == parsed
    if field in {"kcpe_marks", "kcpe_year"}:
        try:
            return int(current) == parsed
        except (TypeError, ValueError):
            return False
    return re.sub(r"\s+", " ", str(current or "").strip()) == parsed
