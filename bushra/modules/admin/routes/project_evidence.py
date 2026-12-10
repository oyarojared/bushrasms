from datetime import date

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from flask_wtf import FlaskForm
from sqlalchemy.exc import SQLAlchemyError
from wtforms import BooleanField, IntegerField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional
from wtforms.widgets import HiddenInput

from .. import admin_bp
from ..services.project_evidence import (
    DETAILS_MAX,
    ProjectError,
    allowed_years,
    can_remove_project,
    can_review,
    current_term,
    open_slot,
    photo_for_token,
    photo_response,
    projects_for_review,
    publish_evidence,
    publish_schools,
    remove_photo,
    remove_project,
    review_schools,
    slot_project_terms,
    slot_projects,
    staff_can_view_project,
    teaching_slots,
)


class ProjectPublishForm(FlaskForm):
    term = SelectField(
        "Term",
        choices=[("I", "Term I"), ("II", "Term II"), ("III", "Term III")],
        validators=[DataRequired()],
    )
    year = SelectField("Year", coerce=int, validators=[DataRequired()])
    competencies = TextAreaField(
        "Competencies Tested",
        validators=[DataRequired(), Length(min=3, max=DETAILS_MAX)],
    )
    comment = TextAreaField(
        "Teacher's comment",
        validators=[DataRequired(), Length(min=3, max=DETAILS_MAX)],
    )
    details = TextAreaField(
        "Project details",
        validators=[DataRequired(), Length(min=3, max=DETAILS_MAX)],
    )
    subject_id = IntegerField("Learning area", validators=[DataRequired()])
    student_id = IntegerField("Learner", validators=[Optional()])
    whole_class = BooleanField("Publish for every learner in this class")
    class_id = IntegerField(widget=HiddenInput(), validators=[DataRequired()])
    stream = StringField(widget=HiddenInput())


def _publish_form():
    form = ProjectPublishForm()
    form.year.choices = [(year, str(year)) for year in allowed_years()]
    return form


def _posted_learner_ids():
    chosen = []
    for raw in request.form.getlist("student_ids"):
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value not in chosen:
            chosen.append(value)
    return chosen


def _name_list(names):
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f" and {names[-1]}"


def _safe_next(fallback):
    target = (request.form.get("next") or "").strip()
    if target.startswith("/admin/project-evidence"):
        return target
    return fallback


@admin_bp.route("/project-evidence", methods=["GET", "POST"])
@login_required
def project_evidence():
    schools = publish_schools(current_user)
    requested_branch = request.values.get("branch", type=int)
    selected_school = next(
        (school for school in schools if school.id == requested_branch), None
    )
    if selected_school is None and len(schools) == 1:
        selected_school = schools[0]
    slots = teaching_slots(
        current_user,
        branch_id=selected_school.id if selected_school is not None else None,
    )
    form = _publish_form()
    requested_class = request.values.get("class_id", type=int)
    requested_stream = (request.values.get("stream") or "").strip()
    if request.method == "GET" and requested_class is None and len(slots) == 1:
        only = slots[0]
        target = {
            "class_id": only["class_id"],
            "stream": only["stream"],
        }
        if selected_school is not None:
            target["branch"] = selected_school.id
        return redirect(url_for("admin.project_evidence", **target))

    slot = None
    if requested_class is not None:
        slot = open_slot(current_user, requested_class, requested_stream)

    if request.method == "GET" and slot is not None:
        form.term.data = current_term()
        form.year.data = date.today().year
        form.class_id.data = slot["class_id"]
        form.stream.data = slot["stream"]

    if form.validate_on_submit():
        slot = open_slot(current_user, form.class_id.data, form.stream.data)
        try:
            result = publish_evidence(
                current_user,
                form.class_id.data,
                form.stream.data,
                form.subject_id.data,
                form.student_id.data,
                form.whole_class.data,
                form.term.data,
                form.year.data,
                form.details.data,
                form.competencies.data,
                form.comment.data,
                request.files.getlist("photos"),
                student_ids=_posted_learner_ids(),
            )
        except ProjectError as error:
            flash(str(error), "danger")
        else:
            if result["whole_class"]:
                flash(
                    f"Published for every learner in {result['label']} ({result['count']}).",
                    "success",
                )
            elif result["count"] == 1:
                flash(f"Published for {result['names'][0]}.", "success")
            else:
                flash(f"Published for {_name_list(result['names'])}.", "success")
            target = {
                "class_id": form.class_id.data,
                "stream": form.stream.data or "",
            }
            if selected_school is not None:
                target["branch"] = selected_school.id
            return redirect(url_for("admin.project_evidence", **target))

    published = []
    published_terms = []
    published_term = ""
    published_year = None
    older_id = None
    if slot is not None:
        try:
            published_terms = slot_project_terms(slot)
            if published_terms:
                requested_year = request.args.get("published_year", type=int)
                requested_term = (request.args.get("published_term") or "").strip()
                chosen = next(
                    (
                        item
                        for item in published_terms
                        if item["year"] == requested_year and item["term"] == requested_term
                    ),
                    None,
                )
                if chosen is None:
                    chosen = published_terms[0]
                published_year = chosen["year"]
                published_term = chosen["term"]
                published, older_id = slot_projects(
                    slot,
                    published_term,
                    published_year,
                    before_id=request.args.get("before", type=int),
                )
        except SQLAlchemyError:
            from ....modals import db

            db.session.rollback()
            flash(
                "Project evidence is not available until the database upgrade has been run.",
                "warning",
            )
    return render_template(
        "project_evidence/publish.html",
        publish_form=form,
        slots=slots,
        slot=slot,
        schools=schools,
        selected_school=selected_school,
        published=published,
        published_terms=published_terms,
        published_term=published_term,
        published_year=published_year,
        older_id=older_id,
        can_review=can_review(current_user),
        can_remove_project=can_remove_project,
        details_max=DETAILS_MAX,
        current_user_id=current_user.id,
    )


@admin_bp.route("/project-evidence/review")
@login_required
def project_evidence_review():
    if not can_review(current_user):
        flash("Only an administrator can review project photos.", "warning")
        return redirect(url_for("admin.project_evidence"))
    schools, school = _selected_review_school()
    projects = []
    older_id = None
    if school is not None:
        try:
            projects, older_id = projects_for_review(
                school.id,
                before_id=request.args.get("before", type=int),
            )
        except SQLAlchemyError:
            from ....modals import db

            db.session.rollback()
            flash(
                "Project evidence is not available until the database upgrade has been run.",
                "warning",
            )
    return render_template(
        "project_evidence/review.html",
        schools=schools,
        school=school,
        projects=projects,
        older_id=older_id,
        remove_form=FlaskForm(),
    )


@admin_bp.route("/project-evidence/<int:project_id>/remove", methods=["POST"])
@login_required
def project_evidence_remove(project_id):
    fallback = url_for("admin.project_evidence")
    if remove_project(current_user, project_id):
        flash("That project was removed. Parents can no longer see those photos.", "success")
    else:
        flash("That project could not be removed.", "warning")
    return redirect(_safe_next(fallback))


@admin_bp.route("/project-evidence/photos/<int:photo_id>/remove", methods=["POST"])
@login_required
def project_evidence_remove_photo(photo_id):
    fallback = url_for("admin.project_evidence_review")
    outcome = remove_photo(current_user, photo_id)
    if outcome == "project":
        flash("The last photo was removed, so the project is gone from the portal.", "success")
    elif outcome == "photo":
        flash("That photo was removed from the portal.", "success")
    else:
        flash("That photo could not be removed.", "warning")
    return redirect(_safe_next(fallback))


@admin_bp.route("/project-evidence/photos/<token>")
@login_required
def project_evidence_photo(token):
    photo = photo_for_token(token)
    if photo is None or not staff_can_view_project(current_user, photo.project):
        abort(404)
    return photo_response(token, thumb=request.args.get("thumb") == "1")


def _selected_review_school():
    schools = review_schools(current_user)
    if not schools:
        return [], None
    requested = request.args.get("branch", type=int)
    if requested is not None:
        match = next((school for school in schools if school.id == requested), None)
        if match is not None:
            return schools, match
    if len(schools) == 1:
        return schools, schools[0]
    return schools, None
