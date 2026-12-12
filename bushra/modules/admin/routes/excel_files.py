import re
from types import SimpleNamespace
from zipfile import BadZipFile

from flask import current_app, flash, redirect, request, send_file, session, url_for
from flask_login import login_required
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from ....modals import db
from ....modals.branches_db import Branch, BranchClasses
from ....modals.staff_db import Teacher
from .. import admin_bp
from ..utils import (
    generate_class_list_excel,
    generate_excel_file,
    get_accessible_branches_query,
    user_can_access_branch,
)
from ..utils.route_protect import admin_required
from ..services.promotion import class_roster
from ..services.student_excel_update import (
    StudentExcelUpdateError,
    update_class_from_workbook,
)

def sanitize_filename(s):
    return re.sub(r"[^\w\- ]", "_", s)


def get_students(branch_id, class_id, stream=None, year=None):
    """
    Fetch students by branch, grade/form, optional stream, and optional year.
    """
    if stream == "":
        stream = None
    students, _year = class_roster(branch_id, class_id, stream=stream, year=year)
    return students


@admin_bp.route("/download_students_excel", methods=["POST", "GET"])
@login_required
def download_students_excel():
    """
    Download students list of the selected branch, grade/form and (stream)
    """
    branch_id = request.form.get("branch", type=int)
    grade_id = request.form.get("gradeid", type=int)
    grade_name = request.form.get("grade") or ""
    stream = request.form.get("stream") or None
    if stream:
        stream = stream.strip()
    year = request.form.get("enrollment_year", type=int) or None

    if not branch_id or not grade_id:
        flash(
            "Please select a branch and grade/form to generate excel file!", "warning"
        )
        return redirect(url_for("admin.student_dash"))

    branch = Branch.query.get(branch_id)
    if not branch or not user_can_access_branch(branch_id):
        flash("You cannot export students for this school.", "warning")
        return redirect(url_for("admin.student_dash"))

    students = get_students(branch_id, grade_id, stream=stream, year=year)

    if not students:
        flash(
            "No students found for the selected branch, grade/form, and stream.", "info"
        )

    # Prepare download filename
    downloaded_file_name = (
        f"{grade_name.upper()}_{stream or ''}_{branch.branch_name.upper()}_STUDENTS"
    )
    downloaded_file_name = sanitize_filename(downloaded_file_name)

    excel_file = generate_class_list_excel(
        school_name=branch.branch_name,
        grade_name=grade_name,
        stream=stream,
        students=students,
        year=year,
    )
    payload = excel_file.getvalue()
    excel_file.seek(0)

    response = send_file(
        excel_file,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"{downloaded_file_name}.xlsx",
    )
    response.headers["Content-Length"] = str(len(payload))
    return response


@admin_bp.route("/update_students_excel", methods=["POST"])
@login_required
@admin_required
def update_students_excel():
    """Fill the downloaded class file, then upload it to update those learners."""
    branch_id = request.form.get("branch", type=int)
    grade_id = request.form.get("gradeid", type=int)
    stream = (request.form.get("stream") or "").strip() or None
    year = request.form.get("enrollment_year", type=int) or None
    upload = request.files.get("excel_file")
    back = _class_list_url(branch_id, grade_id, stream, year)

    if not branch_id or not grade_id or not user_can_access_branch(branch_id):
        _remember_excel_update("You cannot update students for this school.")
        return redirect(url_for("admin.student_dash"))

    school_class = db.session.get(BranchClasses, grade_id)
    if school_class is None or school_class.branch_id != branch_id:
        _remember_excel_update("Choose the class list again, then upload the Excel file.")
        return redirect(url_for("admin.student_dash"))

    if upload is None or not upload.filename:
        _remember_excel_update("Choose the Excel file for this class.")
        return redirect(back)

    try:
        workbook = load_workbook(upload)
    except (OSError, BadZipFile, InvalidFileException):
        _remember_excel_update("The uploaded Excel file is invalid or corrupt.")
        return redirect(back)
    except Exception:
        current_app.logger.exception("Could not read a class update workbook")
        _remember_excel_update("Something went wrong. Please try again.")
        return redirect(back)

    students, _year = class_roster(branch_id, grade_id, stream=stream, year=year)
    if not students:
        _remember_excel_update("Load a class that has students, then upload the Excel file.")
        return redirect(back)

    try:
        result = update_class_from_workbook(students, workbook)
        db.session.commit()
    except StudentExcelUpdateError as error:
        db.session.rollback()
        _remember_excel_update(str(error))
        return redirect(back)
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Could not update students from Excel")
        _remember_excel_update("The class list could not be updated. Please try again.")
        return redirect(back)

    session["student_excel_update"] = {
        "error": "",
        "updated": result["updated"],
        "unchanged": result["unchanged"],
        "skipped": result["skipped"][:8],
        "skipped_count": len(result["skipped"]),
        "skipped_more": max(0, len(result["skipped"]) - 8),
        "problems": result["problems"][:6],
        "problems_more": max(0, len(result["problems"]) - 6),
        "parents_created": result["parents_created"],
    }
    return redirect(back)


def _class_list_url(branch_id, grade_id, stream, year):
    args = {}
    if branch_id:
        args["branch"] = branch_id
    if grade_id:
        args["grade_form"] = grade_id
    if stream:
        args["stream"] = stream
    if year:
        args["enrollment_year"] = year
    return url_for("admin.student_dash", **args)


def _remember_excel_update(message):
    session["student_excel_update"] = {
        "error": message,
        "updated": 0,
        "unchanged": 0,
        "skipped": [],
        "skipped_count": 0,
        "skipped_more": 0,
        "problems": [],
        "problems_more": 0,
        "parents_created": 0,
    }


@admin_bp.route("/download_student_upload_sample", methods=["GET"])
@login_required
@admin_required
def download_student_upload_sample():
    start = request.args.get("start", default=1001, type=int)
    if not start or start < 1:
        start = 1001

    sample_rows = [
        SimpleNamespace(admission_number=start, fullname="Jane Wanjiku"),
        SimpleNamespace(admission_number=start + 1, fullname="John Otieno"),
    ]
    excel_file = generate_excel_file(
        headers=["Adm No", "Fullname"],
        fields=["admission_number", "fullname"],
        data=sample_rows,
    )
    return send_file(
        excel_file,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name="student_upload_sample.xlsx",
    )


@admin_bp.route("download_teachers_excel_file", methods=["GET"])
@login_required
def dowload_teachers_excel_file():
    headers = ["FULLNAME","TEACHER CODE","TSC NUMBER","ID NUMBER","PHONE",
        "EMAIL","EMPLOYER"
    ]
    fields = ["fullname","staff_id","tsc_no","id_no","phone","email",
        "employer"
    ]
      
    try: 
        ids = {b.id for b in get_accessible_branches_query().all()}
        if not ids:
            teachers = []
        else:
            teachers = Teacher.query.filter(Teacher.branch_id.in_(ids)).all()
        if not teachers:
            flash("No teachers in the system yet.", "warning")
            return redirect(url_for("admin.school_staff")) 
        
        excel_file = generate_excel_file(
            headers=headers, 
            fields=fields, 
            data=teachers
        )

        return send_file(
            excel_file,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name="ALL_TEACHERS_LIST.xlsx",
        )
        
    except Exception as e:
        current_app.logger.error(f"Can't generate teacher excel file: {e}") 
        
    # -------- Incase generation of excel file fails -------- #
    flash(
        "An Error occured during the generation of teachers excel sheet! Try later.",
        "danger"
    )  
    return redirect(url_for("admin.school_staff"))
    