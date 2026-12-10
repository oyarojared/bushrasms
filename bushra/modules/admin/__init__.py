from flask import Blueprint, redirect, request, url_for
from flask_login import current_user

from ...modals import db
from ...modals.branches_db import Branch, BranchClasses
from ...modals.subjects_db import Subject, SubjectEligibility

from flask import send_from_directory
from pathlib import Path
from flask import current_app, send_from_directory

admin_bp = Blueprint(
    "admin",
    __name__,
    url_prefix="/admin",
    template_folder="templates",
    static_folder="static",
)


@admin_bp.route('/media/passports/<filename>')
def serve_passport(filename):
    base = Path(current_app.root_path).parent.parent.parent
    folder = base / "uploads" / "passports"

    return send_from_directory(folder, filename)


@admin_bp.before_request
def keep_parents_on_their_portal():
    """Parents never enter the staff system. Photos stay available for their pages."""
    if request.endpoint == "admin.serve_passport":
        return None
    if getattr(current_user, "is_parent", False):
        return redirect(url_for("auth.parent_home"))


# Import routes so they attach to admin_bp
from . import utils
from .routes import (admin, api, branches, excel_files,
                     school_staff, students, subjects, assessments, my_class,
                     messages, parent_notices, project_evidence, promotion, roll_call)
