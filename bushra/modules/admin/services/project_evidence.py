"""Store and publish CBE project photos outside the public web root.

Files live in uploads/project_photos, split across 256 folders so a large
number of schools does not put every picture in one directory. Each photo
is a random token. The original phone file is not kept.
"""

import re
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from secrets import token_hex

from flask import abort, current_app, send_from_directory
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload, subqueryload

from ....modals import db
from ....modals.branches_db import Branch, BranchClasses
from ....modals.project_evidence_db import (
    CbeProject,
    CbeProjectLearner,
    CbeProjectPhoto,
)
from ....modals.staff_db import ClassTeacher, Teacher
from ....modals.students_db import Student
from ....modals.subjects_db import Lesson, Subject, SubjectEligibility
from ..utils.branch_utils import accessible_branch_ids, is_system_admin
from ..utils.class_teacher import list_class_teacher_assignments
from .grades import is_archived_class_name, live_class_name
from .grading_844 import is_844_form, normalize_form_name
from .promotion import live_students_query


TERMS = ("I", "II", "III")
DETAILS_MAX = 100
PUBLISHED_PAGE = 8
MAX_PHOTOS = 8
MAX_BYTES = 8 * 1024 * 1024
DISPLAY_EDGE = 1600
THUMB_EDGE = 480
TOKEN_RE = re.compile(r"[0-9a-f]{64}")
_TERM_RANK = {"I": 1, "II": 2, "III": 3}


class ProjectError(Exception):
    """A problem the teacher can fix before publishing."""


def ensure_project_photo_root(app=None):
    """Create the photo folder. It sits outside the project directory."""
    if app is None:
        root = project_photo_root()
    else:
        root = Path(app.root_path).parent.parent.parent / "uploads" / "project_photos"
        root.mkdir(parents=True, exist_ok=True)
    return root


def project_photo_root():
    configured = current_app.config.get("PROJECT_PHOTO_ROOT")
    if configured:
        root = Path(configured)
    else:
        root = Path(current_app.root_path).parent.parent.parent / "uploads" / "project_photos"
    root.mkdir(parents=True, exist_ok=True)
    return root


def current_term(today=None):
    month = (today or date.today()).month
    if month <= 4:
        return "I"
    if month <= 8:
        return "II"
    return "III"


def allowed_years(today=None):
    year = (today or date.today()).year
    return list(range(year, year + 11))


def can_review(user):
    return bool(
        getattr(user, "is_admin", False)
        or getattr(user, "is_super_admin", False)
        or is_system_admin(user)
    )


def publisher_scope(user):
    """How widely this person may publish project photos."""
    if user is None:
        return "teacher"
    if is_system_admin(user):
        return "all"
    if getattr(user, "is_super_admin", False):
        return "assigned"
    if getattr(user, "is_admin", False):
        return "school"
    return "teacher"


def publish_schools(user):
    """Schools whose grades this person may publish for. Teachers get none."""
    scope = publisher_scope(user)
    if scope == "all":
        return Branch.query.order_by(Branch.branch_name.asc()).all()
    if scope == "assigned":
        allowed = accessible_branch_ids(user) or []
        if not allowed:
            return []
        return (
            Branch.query.filter(Branch.id.in_(allowed))
            .order_by(Branch.branch_name.asc())
            .all()
        )
    if scope == "school":
        branch = db.session.get(Branch, getattr(user, "branch_id", None))
        return [branch] if branch is not None else []
    return []


def teaching_slots(teacher, branch_id=None):
    """CBE classes this person can publish into."""
    if teacher is None:
        return []
    scope = publisher_scope(teacher)
    if scope == "teacher":
        return _assigned_slots(teacher)
    schools = publish_schools(teacher)
    allowed_ids = {school.id for school in schools}
    if scope == "school":
        target_ids = allowed_ids
    elif branch_id in allowed_ids:
        target_ids = {branch_id}
    elif len(allowed_ids) == 1:
        target_ids = allowed_ids
    else:
        return []
    if not target_ids:
        return []
    slots = {}
    classes = BranchClasses.query.filter(BranchClasses.branch_id.in_(target_ids)).all()
    for school_class in classes:
        if not _is_cbe_class(school_class):
            continue
        for stream in _class_streams(school_class):
            _remember_slot(slots, school_class, stream)
    return _collapse_slots(slots)


def open_slot(teacher, class_id, stream):
    stream = (stream or "").strip()
    try:
        class_id = int(class_id)
    except (TypeError, ValueError):
        return None
    school_class = db.session.get(BranchClasses, class_id)
    if school_class is None or not _is_cbe_class(school_class):
        return None
    if stream not in _class_streams(school_class):
        return None
    if not _may_publish_class(teacher, school_class, stream):
        return None
    slots = {}
    _remember_slot(slots, school_class, stream)
    chosen = next(iter(slots.values()))
    chosen["subjects"] = subjects_for(teacher, chosen, school_class)
    learners = live_students_query(
        chosen["branch_id"], chosen["class_id"], chosen["stream"] or None
    ).all()
    chosen["learners"] = [
        {
            "id": student.id,
            "fullname": student.fullname,
            "admission_number": student.admission_number,
        }
        for student in learners
    ]
    return chosen


def subjects_for(teacher, slot, school_class):
    if publisher_scope(teacher) != "teacher":
        return _subject_options(slot, school_class)
    own = _lesson_subjects(teacher.id, slot)
    if own:
        return own
    if _is_class_teacher(teacher, slot):
        return _subject_options(slot, school_class)
    return []


def publish_evidence(
    teacher,
    class_id,
    stream,
    subject_id,
    student_id,
    whole_class,
    term,
    year,
    details,
    competencies,
    comment,
    uploads,
    student_ids=None,
):
    slot = open_slot(teacher, class_id, stream)
    if slot is None:
        raise ProjectError("That class is not one you can publish for.")
    term = (term or "").strip()
    if term not in TERMS:
        raise ProjectError("Choose term I, II, or III.")
    try:
        year = int(year)
    except (TypeError, ValueError):
        raise ProjectError("Choose the year.")
    if year not in allowed_years():
        raise ProjectError("Choose the year.")
    details = _bounded_text(details, "Project details")
    competencies = _bounded_text(competencies, "Competencies tested")
    comment = _bounded_text(comment, "The teacher's comment")
    if len(details) < 3:
        raise ProjectError("Write the project details.")
    if len(competencies) < 3:
        raise ProjectError("Write the competencies tested.")
    if len(comment) < 3:
        raise ProjectError("Write the teacher's comment.")
    try:
        subject_id = int(subject_id)
    except (TypeError, ValueError):
        raise ProjectError("Choose a learning area.")
    subject = next(
        (item for item in slot["subjects"] if item["id"] == subject_id), None
    )
    if subject is None:
        raise ProjectError("Choose a learning area for this class.")
    allowed_ids = {item["id"] for item in slot["learners"]}
    if whole_class:
        chosen_ids = [item["id"] for item in slot["learners"]]
    else:
        raw_ids = student_ids if student_ids else [student_id]
        picked = set()
        for raw in raw_ids:
            try:
                value = int(raw)
            except (TypeError, ValueError):
                continue
            if value not in allowed_ids:
                raise ProjectError("Choose learners in this class.")
            picked.add(value)
        chosen_ids = [item["id"] for item in slot["learners"] if item["id"] in picked]
        if not chosen_ids:
            raise ProjectError(
                "Tick the learners in the photo, or publish for the whole class."
            )
    if not chosen_ids:
        raise ProjectError("This class has no learners to publish to.")

    files = [item for item in uploads or [] if item is not None and getattr(item, "filename", "")]
    if not files:
        raise ProjectError("Add at least one photo before publishing.")
    if len(files) > MAX_PHOTOS:
        raise ProjectError(f"Publish up to {MAX_PHOTOS} photos at a time.")

    tokens = []
    try:
        for upload in files:
            tokens.append(save_project_photo(upload))
        project = CbeProject(
            branch_id=slot["branch_id"],
            class_id=slot["class_id"],
            stream=slot["stream"] or None,
            subject_id=subject["id"],
            learning_area=subject["name"],
            teacher_id=teacher.id,
            term=term,
            year=year,
            details=details,
            competencies=competencies,
            comment=comment,
            whole_class=bool(whole_class),
            created_at=datetime.utcnow(),
        )
        db.session.add(project)
        db.session.flush()
        for student_id in chosen_ids:
            db.session.add(
                CbeProjectLearner(project_id=project.id, student_id=student_id)
            )
        for token in tokens:
            db.session.add(
                CbeProjectPhoto(
                    project_id=project.id,
                    token=token,
                    created_at=datetime.utcnow(),
                )
            )
        names = [
            item["fullname"]
            for item in slot["learners"]
            if item["id"] in set(chosen_ids)
        ]
        db.session.commit()
    except ProjectError:
        db.session.rollback()
        for token in tokens:
            delete_photo_files(token)
        raise
    except Exception:
        db.session.rollback()
        for token in tokens:
            delete_photo_files(token)
        current_app.logger.exception("Project evidence could not be published")
        raise ProjectError("The project could not be published. Try the photos again.")

    return {
        "whole_class": bool(whole_class),
        "count": len(chosen_ids),
        "label": slot["label"],
        "names": names if not whole_class else [],
        "photos": len(tokens),
    }


def save_project_photo(upload):
    """Shrink one upload into a display JPEG and a thumbnail. Return the token."""
    try:
        upload.stream.seek(0)
    except Exception:
        pass
    raw = upload.stream.read(MAX_BYTES + 1)
    if not raw:
        raise ProjectError("One of the photos is empty.")
    if len(raw) > MAX_BYTES:
        raise ProjectError("Each photo must be 8 MB or smaller.")
    try:
        image = Image.open(BytesIO(raw))
        image.load()
        image = ImageOps.exif_transpose(image)
        image = image.convert("RGB")
    except Image.DecompressionBombError:
        raise ProjectError("That photo is too large to process.")
    except (UnidentifiedImageError, OSError, ValueError):
        raise ProjectError("Choose a JPEG, PNG, or WebP photo.")

    token = token_hex(32)
    folder = project_photo_root() / token[:2]
    folder.mkdir(parents=True, exist_ok=True)
    display_path = folder / f"{token}.jpg"
    thumb_path = folder / f"{token}_thumb.jpg"
    display = image.copy()
    display.thumbnail((DISPLAY_EDGE, DISPLAY_EDGE))
    thumb = image.copy()
    thumb.thumbnail((THUMB_EDGE, THUMB_EDGE))
    try:
        display.save(display_path, "JPEG", quality=80, optimize=True)
        thumb.save(thumb_path, "JPEG", quality=75, optimize=True)
    except OSError:
        display_path.unlink(missing_ok=True)
        thumb_path.unlink(missing_ok=True)
        raise ProjectError("That photo could not be saved.")
    image.close()
    return token


def delete_photo_files(token):
    path = _photo_path(token, thumb=False)
    thumb = _photo_path(token, thumb=True)
    for item in (path, thumb):
        if item is not None and item.is_file():
            try:
                item.unlink()
            except OSError:
                current_app.logger.exception("Project photo file could not be deleted")


def photo_response(token, thumb=False):
    path = stored_photo_file(token, thumb=thumb)
    if path is None and thumb:
        path = stored_photo_file(token, thumb=False)
    if path is None:
        abort(404)
    response = send_from_directory(
        path.parent, path.name, mimetype="image/jpeg", max_age=0
    )
    response.headers["Cache-Control"] = "private, max-age=86400"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Content-Disposition"] = "inline"
    return response


def photo_for_token(token):
    if not TOKEN_RE.fullmatch(token or ""):
        return None
    return CbeProjectPhoto.query.filter_by(token=token).first()


def stored_photo_file(token, thumb=False):
    return _photo_path(token, thumb=thumb)


def staff_can_view_project(user, project):
    if project is None or user is None or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_parent", False):
        return False
    if is_system_admin(user):
        return True
    if getattr(user, "is_super_admin", False):
        allowed = accessible_branch_ids(user)
        return allowed is None or project.branch_id in (allowed or [])
    if getattr(user, "branch_id", None) != project.branch_id:
        return False
    if getattr(user, "is_admin", False) or project.teacher_id == user.id:
        return True
    return _teaches_class(user, project.branch_id, project.class_id, project.stream)


def can_remove_project(user, project):
    if not staff_can_view_project(user, project):
        return False
    if can_review(user):
        if is_system_admin(user):
            return True
        if getattr(user, "is_super_admin", False):
            allowed = accessible_branch_ids(user)
            return allowed is None or project.branch_id in (allowed or [])
        return getattr(user, "branch_id", None) == project.branch_id
    return project.teacher_id == getattr(user, "id", None)


def parent_can_view(parent, photo):
    if parent is None or photo is None:
        return False
    from .parents import children_for

    child_ids = [learner.id for learner in children_for(parent)]
    if not child_ids:
        return False
    link = CbeProjectLearner.query.filter(
        CbeProjectLearner.project_id == photo.project_id,
        CbeProjectLearner.student_id.in_(child_ids),
    ).first()
    return link is not None


def remove_project(user, project_id):
    project = db.session.get(CbeProject, project_id)
    if project is None or not can_remove_project(user, project):
        return False
    tokens = [photo.token for photo in project.photos]
    db.session.delete(project)
    db.session.commit()
    for token in tokens:
        delete_photo_files(token)
    return True


def remove_photo(user, photo_id):
    photo = db.session.get(CbeProjectPhoto, photo_id)
    if photo is None or photo.project is None or not can_remove_project(user, photo.project):
        return None
    token = photo.token
    project = photo.project
    db.session.delete(photo)
    db.session.flush()
    remaining = CbeProjectPhoto.query.filter_by(project_id=project.id).count()
    removed_project = remaining == 0
    if removed_project:
        db.session.delete(project)
    db.session.commit()
    delete_photo_files(token)
    return "project" if removed_project else "photo"


def _projects_for_slot(slot):
    query = CbeProject.query.filter_by(
        branch_id=slot["branch_id"], class_id=slot["class_id"]
    )
    stream = slot["stream"] or None
    if stream:
        # Projects saved before a split have no stream. Keep them visible
        # on each stream of that class.
        query = query.filter(
            or_(
                CbeProject.stream == stream,
                CbeProject.stream.is_(None),
                CbeProject.stream == "",
            )
        )
    else:
        school_class = db.session.get(BranchClasses, slot["class_id"])
        if school_class is None or _class_streams(school_class) != [""]:
            query = query.filter(
                or_(CbeProject.stream.is_(None), CbeProject.stream == "")
            )
    return query


def slot_project_terms(slot):
    """Terms that already have projects, newest school term first."""
    rows = (
        _projects_for_slot(slot)
        .with_entities(CbeProject.year, CbeProject.term, func.count(CbeProject.id))
        .group_by(CbeProject.year, CbeProject.term)
        .all()
    )
    rows = sorted(
        rows,
        key=lambda row: (row[0] or 0, _TERM_RANK.get(row[1], 0)),
        reverse=True,
    )
    return [
        {"year": year, "term": term, "count": count}
        for year, term, count in rows
    ]


def slot_projects(slot, term, year, before_id=None, limit=PUBLISHED_PAGE):
    """One page of projects for a single term. The next page starts before older_id."""
    query = _projects_for_slot(slot).options(
        subqueryload(CbeProject.photos),
        subqueryload(CbeProject.learners).joinedload(CbeProjectLearner.student),
        joinedload(CbeProject.teacher),
    ).filter(CbeProject.term == term, CbeProject.year == year)
    if before_id:
        query = query.filter(CbeProject.id < before_id)
    rows = query.order_by(CbeProject.id.desc()).limit(limit + 1).all()
    older_id = rows[limit - 1].id if len(rows) > limit else None
    return rows[:limit], older_id


def review_schools(user):
    if not can_review(user):
        return []
    if is_system_admin(user):
        return Branch.query.order_by(Branch.branch_name.asc()).all()
    if getattr(user, "is_super_admin", False):
        allowed = accessible_branch_ids(user) or []
        if not allowed:
            return []
        return (
            Branch.query.filter(Branch.id.in_(allowed))
            .order_by(Branch.branch_name.asc())
            .all()
        )
    branch = db.session.get(Branch, getattr(user, "branch_id", None))
    return [branch] if branch is not None else []


def projects_for_review(branch_id, before_id=None, limit=PUBLISHED_PAGE):
    """One page of a school's uploads, newest first. The next page starts before older_id."""
    query = CbeProject.query.options(
        subqueryload(CbeProject.photos),
        subqueryload(CbeProject.learners).joinedload(CbeProjectLearner.student),
        joinedload(CbeProject.teacher),
        joinedload(CbeProject.class_),
    ).filter_by(branch_id=branch_id)
    if before_id:
        query = query.filter(CbeProject.id < before_id)
    rows = query.order_by(CbeProject.id.desc()).limit(limit + 1).all()
    older_id = rows[limit - 1].id if len(rows) > limit else None
    return rows[:limit], older_id


def projects_for_student(student):
    if student is None:
        return []
    try:
        rows = (
            CbeProject.query.options(
                subqueryload(CbeProject.photos),
                subqueryload(CbeProject.learners),
            )
            .join(CbeProjectLearner)
            .filter(CbeProjectLearner.student_id == student.id)
            .all()
        )
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Project evidence could not be loaded")
        return []
    rows.sort(
        key=lambda row: (row.year or 0, _TERM_RANK.get(row.term, 0), row.id or 0),
        reverse=True,
    )
    teachers = _subject_teacher_names(rows)
    grade_names = _project_grades(rows)
    items = []
    for row in rows:
        items.append(
            {
                "learning_area": row.learning_area,
                "grade": grade_names.get(row.class_id, ""),
                "stream": (row.stream or "").strip(),
                "term": row.term,
                "year": row.year,
                "details": row.details,
                "competencies": row.competencies,
                "comment": row.comment,
                "whole_class": bool(row.whole_class),
                "shared": (not row.whole_class) and len(row.learners) > 1,
                "teacher": teachers.get(
                    (
                        row.branch_id,
                        row.class_id,
                        row.subject_id,
                        (row.stream or "").strip(),
                    ),
                    "",
                ),
                "photos": [{"token": photo.token} for photo in row.photos],
            }
        )
    return items


def _project_grades(rows):
    class_ids = {row.class_id for row in rows if row.class_id}
    if not class_ids:
        return {}
    classes = BranchClasses.query.filter(BranchClasses.id.in_(class_ids)).all()
    return {school_class.id: live_class_name(school_class.grade_form) for school_class in classes}


def _subject_teacher_names(rows):
    """Name of the teacher allocated to each project's learning area."""
    class_ids = {row.class_id for row in rows if row.subject_id}
    subject_ids = {row.subject_id for row in rows if row.subject_id}
    if not class_ids or not subject_ids:
        return {}
    lessons = Lesson.query.filter(
        Lesson.class_id.in_(class_ids),
        Lesson.subject_id.in_(subject_ids),
    ).all()
    teacher_ids = {lesson.teacher_id for lesson in lessons if lesson.teacher_id}
    people = (
        Teacher.query.filter(Teacher.id.in_(teacher_ids)).all() if teacher_ids else []
    )
    fullnames = {person.id: person.fullname for person in people}
    grouped = {}
    for lesson in lessons:
        grouped.setdefault(
            (lesson.branch_id, lesson.class_id, lesson.subject_id), []
        ).append(lesson)
    wanted = {
        (
            row.branch_id,
            row.class_id,
            row.subject_id,
            (row.stream or "").strip(),
        )
        for row in rows
        if row.subject_id
    }
    resolved = {}
    for branch_id, class_id, subject_id, stream in wanted:
        matches = []
        for lesson in grouped.get((branch_id, class_id, subject_id), []):
            lesson_stream = (lesson.stream or "").strip()
            if stream and lesson_stream and lesson_stream != stream:
                continue
            matches.append(lesson)
        exact = [
            lesson
            for lesson in matches
            if stream and (lesson.stream or "").strip() == stream
        ]
        if exact:
            matches = exact
        names = []
        for lesson in matches:
            name = fullnames.get(lesson.teacher_id)
            if name and name not in names:
                names.append(name)
        resolved[(branch_id, class_id, subject_id, stream)] = _join_names(names)
    return resolved


def _join_names(names):
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f" and {names[-1]}"


def _bounded_text(value, label):
    text = " ".join(str(value or "").split())
    if len(text) > DETAILS_MAX:
        raise ProjectError(f"{label} can be at most {DETAILS_MAX} characters.")
    return text


def _is_cbe_class(school_class):
    if school_class is None:
        return False
    name = school_class.grade_form or ""
    if is_archived_class_name(name):
        return False
    return not is_844_form(normalize_form_name(name))


def _class_streams(school_class):
    raw = school_class.streams or []
    if isinstance(raw, str):
        raw = [raw]
    streams = []
    for item in raw:
        text = str(item or "").strip()
        if text and text not in streams:
            streams.append(text)
    return streams or [""]


def _assigned_slots(teacher):
    slots = {}
    lessons = (
        Lesson.query.options(joinedload(Lesson.class_))
        .filter_by(teacher_id=teacher.id)
        .all()
    )
    for lesson in lessons:
        if not _is_cbe_class(lesson.class_):
            continue
        _remember_slot(slots, lesson.class_, (lesson.stream or "").strip())
    for assignment in list_class_teacher_assignments(teacher):
        if not _is_cbe_class(assignment.class_):
            continue
        _remember_slot(slots, assignment.class_, (assignment.stream or "").strip())
    return _collapse_slots(slots)


def _may_publish_class(teacher, school_class, stream):
    scope = publisher_scope(teacher)
    if scope == "all":
        return True
    if scope == "assigned":
        return school_class.branch_id in set(accessible_branch_ids(teacher) or [])
    if scope == "school":
        return school_class.branch_id == getattr(teacher, "branch_id", None)
    for slot in _assigned_slots(teacher):
        if slot["class_id"] == school_class.id and slot["stream"] == stream:
            return True
    return False


def _remember_slot(slots, school_class, stream):
    if school_class is None:
        return
    stream = (stream or "").strip()
    key = (school_class.id, stream)
    if key in slots:
        return
    branch = school_class.branch
    grade = live_class_name(school_class.grade_form)
    label = f"{grade} {stream}".strip() if stream else grade or "Class"
    slots[key] = {
        "class_id": school_class.id,
        "branch_id": school_class.branch_id,
        "stream": stream,
        "label": label,
        "school": branch.branch_name if branch is not None else "",
    }


def _collapse_slots(slots):
    blank_classes = {class_id for class_id, stream in slots if stream == ""}
    kept = [
        slot
        for (class_id, stream), slot in slots.items()
        if stream == "" or class_id not in blank_classes
    ]
    kept.sort(key=lambda slot: ((slot["school"] or "").casefold(), slot["label"].casefold()))
    return kept


def _lesson_subjects(teacher_id, slot):
    rows = (
        Lesson.query.options(joinedload(Lesson.subject))
        .filter_by(
            teacher_id=teacher_id,
            branch_id=slot["branch_id"],
            class_id=slot["class_id"],
        )
        .all()
    )
    stream = slot["stream"]
    subjects = []
    seen = set()
    for row in rows:
        row_stream = (row.stream or "").strip()
        if stream and row_stream and row_stream != stream:
            continue
        if not stream or not row_stream or row_stream == stream:
            subject = row.subject
            if subject is None or subject.id in seen:
                continue
            seen.add(subject.id)
            subjects.append({"id": subject.id, "name": subject.name})
    subjects.sort(key=lambda item: item["name"].casefold())
    return subjects


def _subject_options(slot, school_class):
    eligible = _eligible_subjects(school_class)
    if eligible:
        return eligible
    rows = (
        Lesson.query.options(joinedload(Lesson.subject))
        .filter_by(branch_id=slot["branch_id"], class_id=slot["class_id"])
        .all()
    )
    subjects = []
    seen = set()
    for row in rows:
        subject = row.subject
        if subject is None or subject.id in seen:
            continue
        seen.add(subject.id)
        subjects.append({"id": subject.id, "name": subject.name})
    subjects.sort(key=lambda item: item["name"].casefold())
    return subjects


def _eligible_subjects(school_class):
    grade = normalize_form_name(school_class.grade_form or "")
    raw = (school_class.grade_form or "").strip()
    wanted = {item.casefold() for item in (grade, raw) if item}
    if not wanted:
        return []
    rows = (
        Subject.query.join(SubjectEligibility)
        .filter(func.lower(SubjectEligibility.grade_form).in_(wanted))
        .order_by(Subject.name.asc())
        .all()
    )
    subjects = []
    seen = set()
    for row in rows:
        if row.id in seen:
            continue
        seen.add(row.id)
        subjects.append({"id": row.id, "name": row.name})
    return subjects


def _is_class_teacher(teacher, slot):
    rows = ClassTeacher.query.filter_by(
        teacher_id=teacher.id,
        branch_id=slot["branch_id"],
        class_id=slot["class_id"],
    ).all()
    stream = slot["stream"]
    for row in rows:
        assigned = (row.stream or "").strip()
        if not assigned or not stream or assigned == stream:
            return True
    return False


def _teaches_class(teacher, branch_id, class_id, stream):
    slot = {
        "branch_id": branch_id,
        "class_id": class_id,
        "stream": (stream or "").strip(),
    }
    if _lesson_subjects(teacher.id, slot):
        return True
    return _is_class_teacher(teacher, slot)


def _photo_path(token, thumb=False):
    if not TOKEN_RE.fullmatch(token or ""):
        return None
    root = project_photo_root().resolve()
    folder = (root / token[:2]).resolve()
    try:
        folder.relative_to(root)
    except ValueError:
        return None
    name = f"{token}_thumb.jpg" if thumb else f"{token}.jpg"
    path = folder / name
    if not path.is_file():
        return None
    return path
