"""Divide one class into two streams without rewriting saved history.

The class stays one grade. Live learners get a stream for today. Exam
papers, marks, roll-call registers, and enrollments from other years stay
on the stream they were recorded with.
"""

from sqlalchemy.orm.attributes import flag_modified

from ....modals import db
from ....modals.assessment_db import ExamPaper
from ....modals.roll_call_db import RollCallMarker
from ....modals.staff_db import ClassTeacher
from ....modals.students_db import StudentEnrollment
from ....modals.subjects_db import Lesson
from .grades import is_archived_class_name, live_class_name
from .promotion import ENROLLMENT_COMPLETED, live_students_query


_RESERVED_STREAMS = {"all", "null", "none", "unassigned"}
_STREAM_NAME_LIMIT = 20


class ClassSplitError(ValueError):
    """The class cannot be split as requested."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _blank(value):
    return not str(value or "").strip()


def existing_stream_names(grade):
    raw = grade.streams or []
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",")]
    names = []
    for item in raw:
        text = str(item or "").strip()
        if text and text.casefold() not in _RESERVED_STREAMS:
            names.append(text)
    return names


def clean_stream_name(value):
    text = " ".join(str(value or "").split())
    if not text:
        raise ClassSplitError("Enter both stream names.")
    if len(text) > _STREAM_NAME_LIMIT:
        raise ClassSplitError("Stream names can be at most 20 characters.")
    if "," in text:
        raise ClassSplitError("Stream names cannot contain a comma.")
    if text.casefold() in _RESERVED_STREAMS:
        raise ClassSplitError(f"{text} cannot be used as a stream name.")
    return text


def split_block_reason(grade):
    if grade is None:
        return "Grade not found."
    if is_archived_class_name(grade.grade_form):
        return "Hidden classes cannot be split."
    if existing_stream_names(grade):
        return "This class already has streams."
    if live_students_query(grade.branch_id, grade.id).first() is None:
        return "This class has no learners to place."
    return None


def split_roster(grade):
    students = live_students_query(grade.branch_id, grade.id).all()
    return [
        {
            "id": student.id,
            "admission_number": student.admission_number,
            "fullname": student.fullname,
            "gender": student.gender or "",
        }
        for student in students
    ]


def _assignments(raw, stream_a, stream_b):
    if not isinstance(raw, list) or not raw:
        raise ClassSplitError("Place every learner in one of the two streams.")
    lookup = {stream_a.casefold(): stream_a, stream_b.casefold(): stream_b}
    chosen = {}
    for item in raw:
        if not isinstance(item, dict):
            raise ClassSplitError("Place every learner in one of the two streams.")
        try:
            student_id = int(item.get("student_id"))
        except (TypeError, ValueError):
            raise ClassSplitError("Place every learner in one of the two streams.")
        label = " ".join(str(item.get("stream") or "").split())
        stream = lookup.get(label.casefold())
        if stream is None:
            raise ClassSplitError("Place every learner in one of the two streams.")
        if student_id in chosen:
            raise ClassSplitError("A learner was placed twice.")
        chosen[student_id] = stream
    return chosen


def _place_current_enrollment(student, grade, stream):
    """Point this year's row at the new stream. Other years stay put."""
    if not student.current_year:
        return
    row = StudentEnrollment.query.filter_by(
        student_id=student.id,
        year=int(student.current_year),
    ).first()
    if row is None or row.class_id != grade.id:
        return
    if row.status == ENROLLMENT_COMPLETED:
        return
    row.stream = stream


def _copy_lessons(grade, stream_a, stream_b):
    """Give both streams the subjects the undivided class was already taught."""
    rows = Lesson.query.filter_by(
        branch_id=grade.branch_id,
        class_id=grade.id,
    ).all()
    covered = {
        ((row.stream or "").strip(), row.subject_id)
        for row in rows
        if not _blank(row.stream)
    }

    def ensure(stream, source):
        key = (stream, source.subject_id)
        if key in covered:
            return
        db.session.add(
            Lesson(
                branch_id=source.branch_id,
                class_id=source.class_id,
                stream=stream,
                subject_id=source.subject_id,
                teacher_id=source.teacher_id,
            )
        )
        covered.add(key)

    for row in list(rows):
        if not _blank(row.stream):
            continue
        if (stream_a, row.subject_id) not in covered:
            row.stream = stream_a
            covered.add((stream_a, row.subject_id))
            ensure(stream_b, row)
        elif (stream_b, row.subject_id) not in covered:
            row.stream = stream_b
            covered.add((stream_b, row.subject_id))
        else:
            db.session.delete(row)


def _copy_class_teachers(grade, stream_a, stream_b):
    rows = ClassTeacher.query.filter_by(
        branch_id=grade.branch_id,
        class_id=grade.id,
    ).all()
    existing = {((row.stream or "").strip(), row.teacher_id) for row in rows}
    for row in rows:
        if not _blank(row.stream) or not row.teacher_id:
            continue
        for stream in (stream_a, stream_b):
            key = (stream, row.teacher_id)
            if key in existing:
                continue
            db.session.add(
                ClassTeacher(
                    branch_id=grade.branch_id,
                    class_id=grade.id,
                    stream=stream,
                    teacher_id=row.teacher_id,
                )
            )
            existing.add(key)


def _copy_roll_call_markers(grade, stream_a, stream_b):
    rows = RollCallMarker.query.filter_by(
        branch_id=grade.branch_id,
        class_id=grade.id,
    ).all()
    existing = {((row.stream or "").strip(), row.teacher_id) for row in rows}
    for row in rows:
        if not _blank(row.stream):
            continue
        for stream in (stream_a, stream_b):
            key = (stream, row.teacher_id)
            if key in existing:
                continue
            db.session.add(
                RollCallMarker(
                    branch_id=grade.branch_id,
                    class_id=grade.id,
                    stream=stream,
                    teacher_id=row.teacher_id,
                )
            )
            existing.add(key)


def split_class(grade, stream_a, stream_b, assignments):
    """
    Add two streams and place each live learner in one of them.

    The caller commits. Nothing here rewrites exam marks or old registers.
    """
    reason = split_block_reason(grade)
    if reason:
        raise ClassSplitError(reason, status=409)

    stream_a = clean_stream_name(stream_a)
    stream_b = clean_stream_name(stream_b)
    if stream_a.casefold() == stream_b.casefold():
        raise ClassSplitError("The two streams need different names.")

    chosen = _assignments(assignments, stream_a, stream_b)
    learners = live_students_query(grade.branch_id, grade.id).all()
    live_ids = {student.id for student in learners}
    if set(chosen) - live_ids:
        raise ClassSplitError("One of those learners is not on this class list.")
    if live_ids - set(chosen):
        raise ClassSplitError("Place every learner in one of the two streams.")

    grade.streams = [stream_a, stream_b]
    flag_modified(grade, "streams")

    by_id = {student.id: student for student in learners}
    for student_id, stream in chosen.items():
        student = by_id[student_id]
        student.stream = stream
        _place_current_enrollment(student, grade, stream)

    _copy_lessons(grade, stream_a, stream_b)
    _copy_class_teachers(grade, stream_a, stream_b)
    _copy_roll_call_markers(grade, stream_a, stream_b)

    grade_name = live_class_name(grade.grade_form) or grade.grade_form
    placed = len(chosen)
    learner_word = "learner" if placed == 1 else "learners"
    return {
        "message": (
            f"{grade_name} now has {stream_a} and {stream_b}. "
            f"{placed} {learner_word} were placed. "
            "Marks, attendance, and earlier years were kept."
        ),
        "target": grade_name,
        "streams": [stream_a, stream_b],
        "placed": placed,
    }


def join_block_reason(grade):
    if grade is None:
        return "Grade not found."
    if is_archived_class_name(grade.grade_form):
        return "Hidden classes cannot be joined."
    if not existing_stream_names(grade):
        return "This class has no streams to join."
    return None


def _agreed_teacher(rows, stream_names, label_of):
    """One teacher only when every current stream has that same teacher."""
    by_stream = {}
    for row in rows:
        by_stream.setdefault(label_of(row), set()).add(row.teacher_id)
    agreed = set()
    for name in stream_names:
        teachers = {teacher_id for teacher_id in by_stream.get(name, set()) if teacher_id}
        if len(teachers) != 1:
            return None
        agreed |= teachers
    if len(agreed) != 1:
        return None
    teacher_id = next(iter(agreed))
    for label, teachers in by_stream.items():
        if label in stream_names:
            continue
        others = {item for item in teachers if item}
        if others and others != {teacher_id}:
            return None
    return teacher_id


def _fold_lessons(grade, stream_names):
    """One class lesson per subject. An unsettled teacher is left unassigned."""
    rows = Lesson.query.filter_by(
        branch_id=grade.branch_id,
        class_id=grade.id,
    ).all()
    grouped = {}
    for row in rows:
        grouped.setdefault(row.subject_id, []).append(row)

    open_subjects = 0
    for lessons in grouped.values():
        teacher_id = _agreed_teacher(
            lessons,
            stream_names,
            lambda row: (row.stream or "").strip(),
        )
        if teacher_id is None:
            open_subjects += 1
            for lesson in lessons:
                db.session.delete(lesson)
            continue
        keeper = lessons[0]
        keeper.stream = None
        keeper.teacher_id = teacher_id
        for lesson in lessons[1:]:
            db.session.delete(lesson)
    return open_subjects


def _fold_class_teachers(grade, stream_names):
    rows = ClassTeacher.query.filter_by(
        branch_id=grade.branch_id,
        class_id=grade.id,
    ).all()
    if not rows:
        return
    names = set(stream_names)
    named = [row for row in rows if (row.stream or "").strip() in names]
    if named:
        teacher_id = _agreed_teacher(
            named,
            stream_names,
            lambda row: (row.stream or "").strip(),
        )
    else:
        blank_teachers = {
            row.teacher_id for row in rows if _blank(row.stream) and row.teacher_id
        }
        teacher_id = next(iter(blank_teachers)) if len(blank_teachers) == 1 else None
    if teacher_id is None:
        for row in rows:
            db.session.delete(row)
        return
    keeper = next((row for row in rows if _blank(row.stream)), rows[0])
    keeper.stream = None
    keeper.teacher_id = teacher_id
    for row in rows:
        if row is not keeper:
            db.session.delete(row)


def _fold_roll_call_markers(grade, stream_names):
    rows = RollCallMarker.query.filter_by(
        branch_id=grade.branch_id,
        class_id=grade.id,
    ).all()
    names = set(stream_names)
    grouped = {}
    for row in rows:
        grouped.setdefault(row.teacher_id, []).append(row)
    for group in grouped.values():
        labels = {(row.stream or "").strip() for row in group}
        keep = (not names) or names.issubset(labels) or "" in labels
        if not keep:
            for row in group:
                db.session.delete(row)
            continue
        keeper = next((row for row in group if not (row.stream or "").strip()), group[0])
        for row in group:
            if row is not keeper:
                db.session.delete(row)
        db.session.flush()
        keeper.stream = ""


def join_class(grade):
    """
    Make a streamed class one group again.

    The caller commits. Exam papers, marks, registers, and other years
    stay on the stream they were recorded with. A subject whose streams
    do not share one teacher is left with no teacher.
    """
    reason = join_block_reason(grade)
    if reason:
        raise ClassSplitError(reason, status=409)

    stream_names = existing_stream_names(grade)
    learners = live_students_query(grade.branch_id, grade.id).all()
    for student in learners:
        student.stream = None
        _place_current_enrollment(student, grade, None)

    open_subjects = _fold_lessons(grade, stream_names)
    _fold_class_teachers(grade, stream_names)
    _fold_roll_call_markers(grade, stream_names)

    grade.streams = []
    flag_modified(grade, "streams")

    grade_name = live_class_name(grade.grade_form) or grade.grade_form
    placed = len(learners)
    learner_word = "learner" if placed == 1 else "learners"
    message = f"{grade_name} is one class again. {placed} {learner_word} are in the class."
    if open_subjects:
        subject_word = "subject needs" if open_subjects == 1 else "subjects need"
        message += f" {open_subjects} {subject_word} a teacher."
    return {
        "message": message,
        "target": grade_name,
        "streams": [],
        "placed": placed,
        "open_subjects": open_subjects,
    }


def exam_paper_for_stream(exam_id, branch_id, class_id, subject_id, stream):
    """
    The paper for this stream, or the undivided class paper when this
    stream does not have one of its own yet.
    """
    rows = ExamPaper.query.filter_by(
        exam_id=exam_id,
        branch_id=branch_id,
        class_id=class_id,
        subject_id=subject_id,
    ).all()
    stream = (stream or "").strip()
    blank = None
    for row in rows:
        label = (row.stream or "").strip()
        if stream and label == stream:
            return row
        if not label and blank is None:
            blank = row
    return blank


def exam_papers_for_stream(exam_id, branch_id, class_id, stream, subject_ids=None):
    """
    Papers for a stream view. A subject that has no stream paper still
    uses the paper saved when the class was one group.
    """
    query = ExamPaper.query.filter_by(
        exam_id=exam_id,
        branch_id=branch_id,
        class_id=class_id,
    )
    if subject_ids is not None:
        subject_ids = list(subject_ids)
        if not subject_ids:
            return []
        query = query.filter(ExamPaper.subject_id.in_(subject_ids))
    rows = query.all()
    stream = (stream or "").strip()
    if not stream:
        blank = {}
        named = {}
        for row in rows:
            label = (row.stream or "").strip()
            if not label:
                blank.setdefault(row.subject_id, row)
            else:
                named.setdefault(row.subject_id, row)
        chosen = dict(named)
        chosen.update(blank)
        return list(chosen.values())

    exact = {}
    blank = {}
    for row in rows:
        label = (row.stream or "").strip()
        if label == stream:
            exact[row.subject_id] = row
        elif not label and row.subject_id not in blank:
            blank[row.subject_id] = row
    chosen = dict(blank)
    chosen.update(exact)
    return list(chosen.values())
