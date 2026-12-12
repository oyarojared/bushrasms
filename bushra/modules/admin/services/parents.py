"""Parent accounts follow the phone number stored on a learner."""

import re
from decimal import Decimal, InvalidOperation

from ....modals import db
from ....modals.assessment_db import Exam, ExamPaper
from ....modals.parents_db import Parent, ParentChild
from ....modals.students_db import Student
from ....modals.subjects_db import Subject
from ..utils.teacher_utils import generate_initial_password
from .grading_844 import is_low_844_grade
from .promotion import uses_current_subjects
from .studs import get_student_academic_history


def canonical_parent_phone(phone):
    """Kenyan mobile numbers that mean the same parent, or None."""
    digits = re.sub(r"\D", "", _phone_text(phone))
    if digits.startswith("254") and len(digits) == 13 and digits[3] == "0":
        digits = "254" + digits[4:]
    if digits.startswith("0") and len(digits) == 10:
        digits = "254" + digits[1:]
    elif len(digits) == 9 and digits[0] in "17":
        digits = "254" + digits
    if len(digits) == 12 and digits.startswith("254") and digits[3] in "17":
        return digits
    return None


def _phone_text(phone):
    """The digits Excel stored, without a trailing .0 or scientific notation."""
    if isinstance(phone, bool):
        return ""
    if isinstance(phone, int):
        return str(phone)
    if isinstance(phone, float):
        if phone != phone or not phone.is_integer():
            return ""
        return str(int(phone))
    text = str(phone or "").strip()
    compact = text.replace(",", "").replace(" ", "")
    if re.fullmatch(r"[+-]?(?:\d+\.0+|\d+(?:\.\d+)?[eE][+-]?\d+)", compact):
        try:
            number = Decimal(compact)
        except InvalidOperation:
            return ""
        if number == number.to_integral():
            return format(number.to_integral(), "f")
        return ""
    return text


def display_phone(phone):
    canonical = canonical_parent_phone(phone) or ""
    if canonical.startswith("254") and len(canonical) == 12:
        return "0" + canonical[3:]
    return canonical


def retire_unlinked_parent(parent_id):
    """A phone with no learner left is not a sign-in."""
    if not parent_id:
        return
    if ParentChild.query.filter_by(parent_id=parent_id).first() is not None:
        return
    parent = db.session.get(Parent, parent_id)
    if parent is None:
        return
    db.session.expire(parent)
    db.session.delete(parent)


def release_parent_account(student):
    """Drop this learner's portal link, and the sign-in if nobody else uses it."""
    link = ParentChild.query.filter_by(student_id=student.id).first()
    if link is None:
        return
    parent_id = link.parent_id
    db.session.delete(link)
    db.session.flush()
    retire_unlinked_parent(parent_id)


def sync_parent_for_student(student):
    """
    Create or move this learner's parent account to match parent_phone.

    A blank or unusable number removes the link. The old number can no
    longer sign in once no learner still uses it. An account that still
    has a learner keeps its PIN.
    """
    raw = str(student.parent_phone or "").strip()
    phone = canonical_parent_phone(raw)
    link = ParentChild.query.filter_by(student_id=student.id).first()

    if raw and phone is None:
        if link:
            release_parent_account(student)
        return "invalid"

    if not phone:
        if link:
            release_parent_account(student)
            return "removed"
        return "skipped"

    parent = Parent.query.filter_by(phone=phone).first()
    created = parent is None
    if created:
        parent = Parent(
            phone=phone,
            fullname=(student.parent_fullname or "").strip() or "Parent",
            pin_hash=generate_initial_password(phone),
        )
        db.session.add(parent)
        db.session.flush()
    elif not (parent.fullname or "").strip() or parent.fullname == "Parent":
        name = (student.parent_fullname or "").strip()
        if name:
            parent.fullname = name

    previous_parent_id = None
    if link and link.parent_id != parent.id:
        previous_parent_id = link.parent_id
        db.session.delete(link)
        db.session.flush()
        link = None
    if link is None:
        db.session.add(ParentChild(parent_id=parent.id, student_id=student.id))
        if previous_parent_id:
            db.session.flush()
            retire_unlinked_parent(previous_parent_id)
        return "created" if created else "linked"
    return "updated"


def ensure_parent_for_phone(phone):
    """Find the account, or build it from learners who already have this number."""
    canonical = canonical_parent_phone(phone)
    if not canonical:
        return None
    parent = Parent.query.filter_by(phone=canonical).first()
    if parent:
        if ParentChild.query.filter_by(parent_id=parent.id).first() is not None:
            return parent
        retire_unlinked_parent(parent.id)
        db.session.commit()
        return None

    students = Student.query.filter(Student.parent_phone.isnot(None)).all()
    matched = [
        student
        for student in students
        if canonical_parent_phone(student.parent_phone) == canonical
    ]
    if not matched:
        return None
    for student in matched:
        sync_parent_for_student(student)
    db.session.commit()
    return Parent.query.filter_by(phone=canonical).first()


def portal_school(learners, student=None):
    """The school named on this page. A child page uses that child's school."""
    if student is not None and student.branch is not None:
        return student.branch
    seen = []
    for learner in learners or []:
        branch = learner.branch
        if branch is not None and all(branch.id != item.id for item in seen):
            seen.append(branch)
    if len(seen) == 1:
        return seen[0]
    return None


def children_for(parent):
    rows = (
        ParentChild.query.filter_by(parent_id=parent.id)
        .join(Student, ParentChild.student_id == Student.id)
        .order_by(Student.fullname.asc())
        .all()
    )
    return [row.student for row in rows if row.student is not None]


def child_for(parent, student_id):
    link = ParentChild.query.filter_by(
        parent_id=parent.id, student_id=student_id
    ).first()
    if not link:
        return None
    return link.student


def published_history(student_id):
    """Exam sittings the school has released for parents."""
    history = get_student_academic_history(student_id)
    if not history:
        return []
    exam_ids = {item["exam_id"] for item in history}
    published = {
        exam_id
        for (exam_id,) in db.session.query(Exam.id)
        .filter(Exam.id.in_(exam_ids), Exam.results_published.is_(True))
        .all()
    }
    return [item for item in history if item["exam_id"] in published]


def _cbe_needs_attention(grade):
    text = str(grade or "").strip().upper()
    return text == "BE" or text.startswith("BE")


def _paper_totals(sitting):
    """Marks available for each learning area in this class and stream."""
    stream = sitting.get("stream") or ""
    papers = ExamPaper.query.filter_by(
        exam_id=sitting.get("exam_id"),
        branch_id=sitting.get("branch_id"),
        class_id=sitting.get("class_id"),
    ).all()
    totals = {}
    for paper in papers:
        paper_stream = paper.stream or ""
        if paper_stream not in ("", stream):
            continue
        if paper.subject_id not in totals or paper_stream == stream:
            totals[paper.subject_id] = paper.marks_out_of
    return totals


def _subjects_on_papers(sitting):
    totals = _paper_totals(sitting)
    if not totals:
        return []
    return (
        Subject.query.filter(Subject.id.in_(totals))
        .order_by(Subject.name.asc())
        .all()
    )


def _expected_subjects(student, sitting):
    """Learning areas this learner was supposed to sit for this exam."""
    if uses_current_subjects(student, sitting.get("class_id")):
        subjects = []
        seen = set()
        for allocation in student.subject_allocations or []:
            subject = allocation.subject
            if subject is None or subject.id in seen:
                continue
            seen.add(subject.id)
            subjects.append(subject)
        if subjects:
            return subjects
    # Earlier CBC exams share one paper list. Option subjects in 8-4-4
    # are not guessed once the learner has left that class.
    if sitting.get("is_844"):
        return []
    return _subjects_on_papers(sitting)


def include_missed_learning_areas(student, sitting):
    """
    Keep a learning area on the report when the learner did not sit it.

    A missing score stays empty so the table can show a dash. Averages
    already counted only the exams that were sat.
    """
    if not sitting or student is None:
        return sitting
    rows = list(sitting.get("subjects") or [])
    seen_ids = {row.get("subject_id") for row in rows if row.get("subject_id")}
    seen_names = {(row.get("subject_name") or "").casefold() for row in rows}
    totals = _paper_totals(sitting)
    for subject in _expected_subjects(student, sitting):
        if subject.id in seen_ids or subject.name.casefold() in seen_names:
            continue
        rows.append(
            {
                "subject_id": subject.id,
                "subject_name": subject.name,
                "subject_code": subject.code,
                "subject_category": subject.category,
                "marks": None,
                "marks_out_of": totals.get(subject.id),
                "grade": None,
                "points": None,
                "comment": None,
                "teacher_initials": None,
            }
        )
    rows.sort(key=lambda row: (row.get("subject_name") or "").casefold())
    sitting["subjects"] = rows
    return sitting


def subjects_needing_attention(sitting):
    """Subjects the school already treats as needing attention."""
    rows = []
    for subject in (sitting or {}).get("subjects") or []:
        grade = str(subject.get("grade") or "").strip()
        if sitting.get("is_844"):
            if not is_low_844_grade(grade):
                continue
            note = grade
        elif _cbe_needs_attention(grade):
            note = "Below Expectation"
        else:
            continue
        rows.append(
            {
                "name": subject.get("subject_name") or "Subject",
                "grade": grade,
                "note": note,
                "marks": subject.get("marks"),
                "marks_out_of": subject.get("marks_out_of"),
            }
        )
    return rows


def subject_chart(sitting):
    """Each subject as a percentage, so different mark totals can share one line."""
    points = []
    for subject in (sitting or {}).get("subjects") or []:
        try:
            score = float(subject.get("marks"))
            total = float(subject.get("marks_out_of") or 100)
        except (TypeError, ValueError):
            continue
        if total <= 0:
            continue
        points.append(
            {
                "name": subject.get("subject_name") or "Subject",
                "pct": max(0, min(100, round(score / total * 100, 1))),
                "grade": subject.get("grade") or "",
            }
        )
    return points
