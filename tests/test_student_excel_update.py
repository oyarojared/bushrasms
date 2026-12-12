from datetime import date
from io import BytesIO

from openpyxl import Workbook, load_workbook
from werkzeug.datastructures import FileStorage

from ..bushra.modals.branches_db import Branch, BranchClasses
from ..bushra.modals.parents_db import Parent, ParentChild
from ..bushra.modals.staff_db import Teacher
from ..bushra.modals.students_db import Student
from ..bushra.modules.admin.services.parents import sync_parent_for_student
from ..bushra.modules.admin.services.student_excel_update import (
    StudentExcelUpdateError,
    update_class_from_workbook,
)
from ..bushra.modules.admin.utils.file_utils import generate_class_list_excel
from ..bushra.modules.admin.utils.teacher_utils import hash_staff_password


def _school(db):
    branch = Branch(
        branch_name="Update School",
        school_code="UP001",
        branch_manager="Head",
        branch_level="Mixed",
        school_gender="Co-ed",
        school_type="Day",
        email="up001@example.com",
    )
    db.session.add(branch)
    db.session.flush()
    school_class = BranchClasses(
        branch_id=branch.id,
        grade_form="Grade 7",
        streams=["A"],
        class_year="2026",
    )
    db.session.add(school_class)
    db.session.flush()
    return branch, school_class


def _learner(db, branch, school_class, name, admission, **extra):
    student = Student(
        fullname=name,
        admission_number=admission,
        branch_id=branch.id,
        class_id=school_class.id,
        stream="A",
        gender="F",
        parent_phone="0712000000",
        **extra,
    )
    db.session.add(student)
    db.session.flush()
    return student


def _workbook(headers, rows):
    book = Workbook()
    sheet = book.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    return book


def test_filled_cells_update_and_blank_cells_stay(db):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Amina Ali", 11)
    sync_parent_for_student(student)
    db.session.commit()

    book = _workbook(
        ["ADM NO", "FULLNAME", "GENDER", "PHONE"],
        [[11, None, "Male", "0712345678"]],
    )
    result = update_class_from_workbook([student], book)
    db.session.commit()

    assert result["updated"] == 1
    assert result["unchanged"] == 0
    assert result["parents_created"] == 1
    assert student.fullname == "Amina Ali"
    assert student.gender == "M"
    assert student.parent_phone == "0712345678"
    assert student.admission_number == 11
    assert Parent.query.filter_by(phone="254712345678").count() == 1
    assert Parent.query.filter_by(phone="254712000000").count() == 0


def test_a_blank_phone_does_not_remove_the_parent_sign_in(db):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Amina Ali", 11)
    sync_parent_for_student(student)
    db.session.commit()

    book = _workbook(["ADM NO", "PHONE", "GENDER"], [[11, None, None]])
    result = update_class_from_workbook([student], book)
    db.session.commit()

    assert result["updated"] == 0
    assert result["unchanged"] == 1
    assert student.parent_phone == "0712000000"
    assert ParentChild.query.filter_by(student_id=student.id).count() == 1


def test_a_phone_excel_stored_as_a_number_creates_the_parent_sign_in(db):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Amina Ali", 11)
    student.parent_phone = None
    kept = _learner(db, branch, school_class, "Zahra Hassan", 12)
    sync_parent_for_student(kept)
    db.session.commit()

    book = _workbook(
        ["ADM NO", "PHONE"],
        [[11, 712345678.0], [12, "0712000000"]],
    )
    result = update_class_from_workbook([student, kept], book)
    db.session.commit()

    assert result["problems"] == []
    assert result["parents_created"] == 1
    assert student.parent_phone == "0712345678"
    assert Parent.query.filter_by(phone="254712345678").count() == 1
    assert ParentChild.query.filter_by(student_id=student.id).count() == 1
    assert kept.parent_phone == "0712000000"
    assert ParentChild.query.filter_by(student_id=kept.id).count() == 1


def test_an_invalid_phone_is_left_unchanged(db):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Amina Ali", 11)
    sync_parent_for_student(student)
    db.session.commit()

    book = _workbook(["Adm No", "Phone"], [[11, "123"]])
    result = update_class_from_workbook([student], book)

    assert result["updated"] == 0
    assert result["problems"]
    assert student.parent_phone == "0712000000"
    assert ParentChild.query.filter_by(student_id=student.id).count() == 1


def test_the_class_file_names_the_school_and_keeps_phone_as_text(db):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Amina Ali", 11)
    student.parent_phone = "712345678.0"
    student.knec_assessment_no = "B0001"
    saved = generate_class_list_excel(branch.branch_name, "Grade 7", "A", [student])
    book = load_workbook(saved)
    sheet = book.active

    assert sheet["A1"].value == "Update School"
    assert sheet["A1"].font.name == "Calibri"
    assert sheet["A2"].value == "Grade 7 · A"
    headers = [cell.value for cell in sheet[4]]
    assert headers[:6] == [
        "ADM NO",
        "FULLNAME",
        "GENDER",
        "ASSESSMENT NO",
        "PHONE",
        "PARENT NAME",
    ]
    assert headers[-1] == "KCPE YEAR"
    phone = sheet.cell(5, 5)
    assert phone.value == "0712345678"
    assert isinstance(phone.value, str)
    assert phone.number_format == "@"
    assert phone.data_type == "s"

    phone.value = "0799000111"
    result = update_class_from_workbook([student], book)
    assert result["updated"] == 1
    assert student.parent_phone == "0799000111"
    assert student.knec_assessment_no == "B0001"


def test_the_class_file_can_fill_in_an_assessment_number(db):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Amina Ali", 11, knec_assessment_no="OLD1")
    kept = _learner(db, branch, school_class, "Zahra Hassan", 12, knec_assessment_no="KEEP9")

    book = _workbook(
        ["ADM NO", "ASSESSMENT NO"],
        [[11, "B000330121"], [12, None]],
    )
    result = update_class_from_workbook([student, kept], book)

    assert result["updated"] == 1
    assert result["unchanged"] == 1
    assert student.knec_assessment_no == "B000330121"
    assert kept.knec_assessment_no == "KEEP9"


def test_an_admission_number_outside_the_class_is_skipped(db):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Amina Ali", 11)
    before = Student.query.count()

    book = _workbook(
        ["ADM NO", "GENDER"],
        [[11, "Female"], [99, "Male"]],
    )
    result = update_class_from_workbook([student], book)
    db.session.commit()

    assert result["skipped"] == ["99"]
    assert result["unchanged"] == 1
    assert Student.query.count() == before
    assert student.gender == "F"


def test_the_file_must_have_an_admission_number_column(db):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Amina Ali", 11)
    book = _workbook(["PHONE"], [["0712345678"]])

    try:
        update_class_from_workbook([student], book)
    except StudentExcelUpdateError as error:
        assert "Adm No" in str(error)
    else:
        raise AssertionError("missing Adm No column was accepted")


def test_uploading_the_class_file_updates_that_class(db, client):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Amina Ali", 11, dob=date(2012, 4, 3))
    admin = Teacher(
        branch_id=branch.id,
        employer="TSC",
        fullname="Update Head",
        gender="F",
        title="Mrs.",
        phone="0711000099",
        username="updatehead",
        password_hash=hash_staff_password("secret12"),
        is_admin=True,
    )
    db.session.add(admin)
    db.session.commit()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(admin.id)
        sess["_fresh"] = True

    book = _workbook(
        ["ADM NO", "GENDER", "DOB", "PHONE"],
        [[11, "", "", "0799000111"]],
    )
    stream = BytesIO()
    book.save(stream)
    stream.seek(0)
    response = client.post(
        "/admin/update_students_excel",
        data={
            "branch": branch.id,
            "gradeid": school_class.id,
            "stream": "A",
            "excel_file": FileStorage(
                stream=stream,
                filename="grade7.xlsx",
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )

    db.session.refresh(student)
    assert response.status_code == 200
    assert b'id="excelUpdateModal"' in response.data
    assert b'data-updated="1"' in response.data
    assert b"1 student(s) updated" not in response.data
    assert student.parent_phone == "0799000111"
    assert student.gender == "F"
    assert student.dob == date(2012, 4, 3)
