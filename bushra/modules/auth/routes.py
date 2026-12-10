from functools import wraps

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash

from ...modals import db

from ...modals.staff_db import Teacher
from ..admin.services.parent_notices import (
    inbox_page as parent_notice_inbox,
    open_notice,
)
from ..admin.services.parents import (
    child_for,
    children_for,
    ensure_parent_for_phone,
    portal_school,
    published_history,
    subject_chart,
    include_missed_learning_areas,
    subjects_needing_attention,
    retire_unlinked_parent,
)
from ..admin.services.project_evidence import (
    parent_can_view,
    photo_for_token,
    photo_response,
    projects_for_student,
)
from ..admin.services.grading_844 import normalize_form_name
from ..admin.services.report import MissingPerformanceLevels, NoExamMarks
from ..admin.services.report_pdf import pdf_http_headers, render_class_report_pdf
from ..admin.services.roll_call import student_attendance
from .forms import LoginForm, ParentLoginForm

auth_bp = Blueprint(
    "auth",
    __name__,
    url_prefix="/auth",
    template_folder="templates",
    static_folder="static",
)


def _parent_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not getattr(current_user, "is_authenticated", False) or not getattr(
            current_user, "is_parent", False
        ):
            return redirect(url_for("auth.parent_login", next=request.path))
        if not children_for(current_user):
            parent_id = current_user.id
            logout_user()
            retire_unlinked_parent(parent_id)
            db.session.commit()
            flash(
                "This number is no longer on a learner, so it cannot sign in.",
                "danger",
            )
            return redirect(url_for("auth.parent_login"))
        return view(*args, **kwargs)

    return wrapped


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated and not getattr(current_user, "is_parent", False):
        return redirect(url_for("admin.assessment_dash"))
    if getattr(current_user, "is_parent", False):
        return redirect(url_for("auth.parent_home"))

    form = LoginForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        password = form.password.data.strip()

        user = Teacher.query.filter_by(username=username).first()
        if not user or not check_password_hash(user.password_hash, password):
            flash("Invalid username or password", "danger")
        else:
            # Replace manual session handling with Flask-Login
            login_user(user, remember=form.remember_me.data)

            # Redirect to the page user wanted or dashboard
            next_page = request.args.get("next")
            return redirect(next_page or url_for("admin.admin_dash"))

    return render_template("login.html", form=form)


@auth_bp.route("/parent-login", methods=["GET", "POST"])
def parent_login():
    if getattr(current_user, "is_parent", False):
        return redirect(url_for("auth.parent_home"))

    form = ParentLoginForm()
    if form.validate_on_submit():
        parent = ensure_parent_for_phone(form.phone.data)
        pin = (form.pin.data or "").strip()
        if (
            not parent
            or not pin.isdigit()
            or not check_password_hash(parent.pin_hash, pin)
        ):
            flash(
                "That phone number or PIN is not right. The school must have your number on the learner's record. The PIN is the last 4 digits of that number.",
                "danger",
            )
        else:
            login_user(parent, remember=True)
            nxt = request.args.get("next") or ""
            if nxt.startswith("/auth/parent"):
                return redirect(nxt)
            return redirect(url_for("auth.parent_home"))

    return render_template("parent_login.html", form=form)


@auth_bp.route("/parent")
@_parent_required
def parent_home():
    learners = children_for(current_user)
    if len(learners) == 1:
        return redirect(url_for("auth.parent_child", student_id=learners[0].id))
    return render_template(
        "parent_home.html",
        learners=learners,
        school=portal_school(learners),
    )


@auth_bp.route("/parent/children/<int:student_id>")
@_parent_required
def parent_child(student_id):
    student = child_for(current_user, student_id)
    if student is None:
        abort(404)
    try:
        history = published_history(student.id)
    except Exception:
        current_app.logger.exception("Parent results could not be loaded")
        history = []
        flash("Results could not be loaded yet.", "warning")
    learners = children_for(current_user)
    attendance = student_attendance(student.id)
    show = _shows_cbe_projects(student)
    return render_template(
        "parent_child.html",
        student=student,
        learners=learners,
        school=portal_school(learners, student),
        history=history,
        attendance=attendance,
        show_cbe_projects=show,
        projects=projects_for_student(student) if show else [],
        passport=_passport_name(student),
    )


@auth_bp.route("/parent/project-photos/<token>")
@_parent_required
def parent_project_photo(token):
    photo = photo_for_token(token)
    if photo is None or not parent_can_view(current_user, photo):
        abort(404)
    return photo_response(token, thumb=request.args.get("thumb") == "1")


@auth_bp.route("/parent/notices")
@_parent_required
def parent_notices():
    page = request.args.get("page", 1, type=int) or 1
    if page < 1:
        page = 1
    listing = parent_notice_inbox(current_user, page)
    if listing is None:
        flash("Notifications could not be loaded yet.", "warning")
        return redirect(url_for("auth.parent_home"))
    if listing.pages and page > listing.pages:
        return redirect(url_for("auth.parent_notices", page=listing.pages))
    learners = children_for(current_user)
    return render_template(
        "parent_notices.html",
        listing=listing,
        learners=learners,
        school=portal_school(learners),
    )


@auth_bp.route("/parent/notices/<int:recipient_id>")
@_parent_required
def parent_notice(recipient_id):
    item = open_notice(current_user, recipient_id)
    if item is None:
        flash("That notification is not in your portal.", "warning")
        return redirect(url_for("auth.parent_notices"))
    learners = children_for(current_user)
    return render_template(
        "parent_notice.html",
        item=item,
        learners=learners,
        school=portal_school(learners),
    )


def _shows_cbe_projects(student):
    """Form 3 and Form 4 are 8-4-4 and do not have CBE projects."""
    class_info = getattr(student, "class_info", None)
    grade = getattr(class_info, "grade_form", "") if class_info else ""
    return normalize_form_name(grade or "") not in ("Form 3", "Form 4")


def _published_history(student_id):
    try:
        return published_history(student_id) or []
    except Exception:
        current_app.logger.exception("Parent results could not be loaded")
        return []


def _match_sitting(history, exam_id, class_id, stream):
    stream = stream or ""
    return next(
        (
            item
            for item in history
            if item["exam_id"] == exam_id
            and item["class_id"] == class_id
            and (item.get("stream") or "") == stream
        ),
        None,
    )


def _published_sitting(student_id, exam_id, class_id, stream):
    return _match_sitting(_published_history(student_id), exam_id, class_id, stream)


@auth_bp.route("/parent/children/<int:student_id>/report")
@_parent_required
def parent_report(student_id):
    student = child_for(current_user, student_id)
    if student is None:
        abort(404)
    history = _published_history(student.id)
    sitting = _match_sitting(
        history,
        request.args.get("exam", type=int),
        request.args.get("grade", type=int),
        request.args.get("stream", ""),
    )
    if sitting is None:
        flash("That exam is not open for parents yet.", "warning")
        return redirect(url_for("auth.parent_child", student_id=student.id))
    include_missed_learning_areas(student, sitting)
    learners = children_for(current_user)
    return render_template(
        "parent_report.html",
        student=student,
        sitting=sitting,
        history=history,
        learners=learners,
        school=portal_school(learners, student),
        chart=subject_chart(sitting),
        attention=subjects_needing_attention(sitting),
    )


@auth_bp.route("/parent/children/<int:student_id>/report.pdf")
@_parent_required
def parent_report_pdf(student_id):
    """The same single-learner report card the school prints."""
    student = child_for(current_user, student_id)
    if student is None:
        abort(404)
    sitting = _published_sitting(
        student.id,
        request.args.get("exam", type=int),
        request.args.get("grade", type=int),
        request.args.get("stream", ""),
    )
    if sitting is None:
        flash("That exam is not open for parents yet.", "warning")
        return redirect(url_for("auth.parent_child", student_id=student.id))
    try:
        pdf, filename = render_class_report_pdf(
            {
                "branch_id": sitting["branch_id"],
                "class_id": sitting["class_id"],
                "exam_id": sitting["exam_id"],
                "stream": sitting.get("stream") or None,
                "student_id": student.id,
                "include_ranking": True,
            }
        )
    except NoExamMarks:
        flash("This report card is not ready yet.", "warning")
        return redirect(url_for("auth.parent_child", student_id=student.id))
    except MissingPerformanceLevels:
        flash(
            "This report card is not ready yet. The school has not set performance levels for this class.",
            "warning",
        )
        return redirect(url_for("auth.parent_child", student_id=student.id))
    except Exception:
        current_app.logger.exception("Parent report card could not be generated")
        flash(
            "Could not prepare that report card. Marks or grading may still be incomplete.",
            "warning",
        )
        return redirect(url_for("auth.parent_child", student_id=student.id))

    response = make_response(pdf)
    response.headers.update(pdf_http_headers(filename))
    return response


def _passport_name(student):
    photo = (student.passport or "").strip()
    if not photo:
        return "default.jpg"
    return photo


@auth_bp.route("/logout")
@login_required
def logout():
    was_parent = getattr(current_user, "is_parent", False)
    logout_user()
    flash("You have been logged out successfully.", "success")
    if was_parent:
        return redirect(url_for("auth.parent_login"))
    return redirect(url_for("auth.login"))
