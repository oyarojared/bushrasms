from ....modals import db
from collections import defaultdict
from sqlalchemy import or_
from sqlalchemy.orm import joinedload
from ....modals.students_db import Student, StudentSubjectAllocation
from ....modals.staff_db import Teacher, ClassTeacher
from ....modals.subjects_db import Lesson, Subject
from ....modals.assessment_db import Exam, ExamPaper, StudentExamMark
from ....modals.branches_db import Branch, BranchClasses
from .report import (
    build_passport_path,
    build_static_image_path,
    build_pdf_image_data_uri,
    exam_rank_sort_key,
    load_class_students_for_report,
    NoExamMarks,
    sitting_stream_by_student,
    student_ids_who_sat_exam,
    _change_label,
    _is_secondary_exam_class,
    _lesson_for_subject,
    _mark_percent,
    _paper_for_subject,
)


from .grades import live_class_name
from .subs import form34_report_subject_sort_key


# =========================================================
# Utilities
# =========================================================
def normalize_form_name(form_name: str) -> str:
    if not form_name:
        return ""
    form_name = live_class_name(form_name).strip().lower()
    if "form" in form_name:
        num = "".join(filter(str.isdigit, form_name))
        return f"Form {num}"
    
    # Handle IGCSE class
    ig_name = form_name.strip().lower()
    if "igcse" in ig_name:
        return "IGCSE"
    
    return form_name.title()


def is_844_form(normalized_form: str) -> bool:
    return normalized_form in ("Form 3", "Form 4", "IGCSE")


def teacher_initials(teacher: Teacher):
    if not teacher:
        return None
    names = teacher.fullname.split()
    # Take the first letter of the first two names, uppercase, join with dot
    initials = ".".join(n[0].upper() for n in names[:2])
    return initials


# =========================================================
# KCSE GRADE → POINTS (SOURCE OF TRUTH)
# =========================================================
GRADE_POINTS = {
    "A": 12,
    "A-": 11,
    "B+": 10,
    "B": 9,
    "B-": 8,
    "C+": 7,
    "C": 6,
    "C-": 5,
    "D+": 4,
    "D": 3,
    "D-": 2,
    "E": 1,
}

LETTER_FAMILY_COMMENTS = {
    "A": "Excellent.",
    "B": "Very good.",
    "C": "Satisfactory.",
    "D": "Need Improvement.",
    "E": "Poor.",
}

LETTER_FAMILY_REMARKS = {
    "A": "Excellent performance. Keep it up!",
    "B": "Very good work. Aim higher.",
    "C": "Good effort. Can do better.",
    "D": "Fair performance. Put more effort.",
    "E": "Below average. Needs serious improvement.",
}

GRADE_COMMENTS = {
    grade: LETTER_FAMILY_COMMENTS[grade[0]]
    for grade in GRADE_POINTS
}


# =========================================================
# STATIC 8-4-4 GRADING (MARK → GRADE ONLY)
# =========================================================
EIGHT_FOUR_FOUR_GRADING = {
    "LANGUAGES": [
        (0, 27, "E"),
        (28, 32, "D-"),
        (33, 37, "D"),
        (38, 42, "D+"),
        (43, 47, "C-"),
        (48, 52, "C"),
        (53, 57, "C+"),
        (58, 62, "B-"),
        (63, 67, "B"),
        (68, 72, "B+"),
        (73, 77, "A-"),
        (78, 100, "A"),
    ],
    "SCIENCE & TECHNOLOGY": [
        (0, 14, "E"),
        (15, 19, "D-"),
        (20, 24, "D"),
        (25, 29, "D+"),
        (30, 34, "C-"),
        (35, 39, "C"),
        (40, 44, "C+"),
        (45, 49, "B-"),
        (50, 54, "B"),
        (55, 59, "B+"),
        (60, 64, "A-"),
        (65, 100, "A"),
    ],
    "MATHEMATICS": [
        (0, 11, "E"),
        (12, 18, "D-"),
        (19, 24, "D"),
        (25, 30, "D+"),
        (31, 36, "C-"),
        (37, 42, "C"),
        (43, 48, "C+"),
        (49, 54, "B-"),
        (55, 59, "B"),
        (60, 64, "B+"),
        (65, 69, "A-"),
        (70, 100, "A"),
    ],
    "ARTS & HUMANITIES": [
        (0, 29, "E"),
        (30, 34, "D-"),
        (35, 39, "D"),
        (40, 44, "D+"),
        (45, 49, "C-"),
        (50, 54, "C"),
        (55, 59, "C+"),
        (60, 64, "B-"),
        (65, 69, "B"),
        (70, 74, "B+"),
        (75, 79, "A-"),
        (80, 100, "A"),
    ],
}


def resolve_844_grade(score, subject_category):
    """
    Returns:
        grade (str)
        points (int)  → KCSE points (A=12 ... E=1)
    """
    category = subject_category.upper()
    for min_s, max_s, grade in EIGHT_FOUR_FOUR_GRADING.get(category, []):
        if min_s <= score <= max_s:
            return grade, GRADE_POINTS.get(grade, 1)
    return "E", 1


# =========================================================
# AGGREGATE POINTS → FINAL GRADE SCALE
# =========================================================
AGGREGATE_POINT_SCALE = [
    (7, 10, "E"),
    (11, 17, "D-"),
    (18, 24, "D"),
    (25, 31, "D+"),
    (32, 38, "C-"),
    (39, 45, "C"),
    (46, 52, "C+"),
    (53, 59, "B-"),
    (60, 66, "B"),
    (67, 73, "B+"), 
    (74, 79, "A-"), 
    (80, 84, "A"), 
]

def aggregate_to_final_grade(points):
    for min_p, max_p, grade in AGGREGATE_POINT_SCALE:
        if min_p <= points <= max_p:
            return grade
    return "E"


def simplify_844_grade(grade):
    """Collapse letter grades into A–E buckets for analytics charts."""
    if not grade:
        return None
    letter = str(grade).strip().upper()[0]
    if letter in ("A", "B", "C", "D", "E"):
        return letter
    return None


def subject_comment(grade):
    family = simplify_844_grade(grade)
    if not family:
        return None
    return LETTER_FAMILY_COMMENTS.get(family)


def performance_remark(grade):
    family = simplify_844_grade(grade)
    if not family:
        return None
    return LETTER_FAMILY_REMARKS.get(family)


def is_low_844_grade(grade):
    bucket = simplify_844_grade(grade)
    return bucket in ("D", "E")


def compute_844_aggregate(all_subject_points):
    """Compute KCSE aggregate total and mean grade from subject point rows.

    Ranking and mean grade use a 7-paper cluster:
    Mathematics + best language + the next 5 highest remaining papers.
    """
    empty = {
        "total_points": 0,
        "mean_grade": "—",
        "papers_used": 0,
        "complete": False,
    }
    if not all_subject_points:
        return empty

    math_points = [
        s["points"]
        for s in all_subject_points
        if str(s.get("category", "")).upper() == "MATHEMATICS"
    ]
    math_points = math_points[0] if math_points else 0

    language_points = [
        s["points"]
        for s in all_subject_points
        if str(s.get("category", "")).upper() == "LANGUAGES"
    ]
    language_points = max(language_points) if language_points else 0

    math_index = next(
        (
            i
            for i, s in enumerate(all_subject_points)
            if str(s.get("category", "")).upper() == "MATHEMATICS"
        ),
        None,
    )

    language_indices = [
        i
        for i, s in enumerate(all_subject_points)
        if str(s.get("category", "")).upper() == "LANGUAGES"
    ]

    best_language_index = None
    if language_indices:
        best_language_index = max(
            language_indices,
            key=lambda i: all_subject_points[i]["points"],
        )

    remaining_points = [
        s["points"]
        for i, s in enumerate(all_subject_points)
        if i not in (math_index, best_language_index)
    ]

    best_five = sorted(remaining_points, reverse=True)[:5]
    has_math = math_index is not None
    has_language = best_language_index is not None
    papers_used = (1 if has_math else 0) + (1 if has_language else 0) + len(best_five)
    complete = has_math and has_language and len(best_five) == 5
    total_points = math_points + language_points + sum(best_five)

    return {
        "total_points": total_points,
        "mean_grade": aggregate_to_final_grade(total_points),
        "papers_used": papers_used,
        "complete": complete,
    }


def _term_sort_key(term):
    return {"I": 1, "II": 2, "III": 3}.get(term, 0)


def _exam_chronological_key(exam):
    return (exam.year, _term_sort_key(exam.term), (exam.name or "").lower())


def _844_exam_sort_key(year, term, name, exam_id):
    return (
        int(year or 0),
        _term_sort_key(term),
        (name or "").lower(),
        int(exam_id or 0),
    )


def previous_844_subject_marks(student_ids, current_exam_id):
    """The 8-4-4 exam just before this one, with each subject's mark."""
    if not student_ids or not current_exam_id:
        return {}

    current = db.session.get(Exam, current_exam_id)
    if current is None:
        return {}
    current_key = _844_exam_sort_key(current.year, current.term, current.name, current.id)

    rows = (
        db.session.query(StudentExamMark, ExamPaper, Exam, BranchClasses, Subject)
        .join(ExamPaper, StudentExamMark.exam_paper_id == ExamPaper.id)
        .join(Exam, ExamPaper.exam_id == Exam.id)
        .join(BranchClasses, ExamPaper.class_id == BranchClasses.id)
        .join(Subject, ExamPaper.subject_id == Subject.id)
        .filter(StudentExamMark.student_id.in_(list(student_ids)))
        .all()
    )

    best_exam = {}
    by_subject = {}
    for mark, paper, exam, school_class, subject in rows:
        if mark.marks is None or not _is_secondary_exam_class(school_class.grade_form):
            continue
        sort_key = _844_exam_sort_key(exam.year, exam.term, exam.name, exam.id)
        if sort_key >= current_key:
            continue
        chosen = best_exam.get(mark.student_id)
        if chosen is None or sort_key > chosen[0]:
            best_exam[mark.student_id] = (sort_key, exam.id, exam.name)
        by_subject[(mark.student_id, exam.id, subject.id)] = {
            "marks": float(mark.marks),
            "out_of": int(paper.marks_out_of or 100),
            "percent": _mark_percent(mark.marks, paper.marks_out_of),
        }

    chosen = {}
    for student_id, (_sort_key, exam_id, exam_name) in best_exam.items():
        subjects = {
            subject_id: item
            for (owner_id, sitting_id, subject_id), item in by_subject.items()
            if owner_id == student_id and sitting_id == exam_id
        }
        chosen[student_id] = {
            "name": exam_name,
            "subjects": subjects,
        }
    return chosen


def _collect_844_point_rows(student, exam):
    """Collect subject point rows for aggregate grading on one exam."""
    branch = student.branch
    class_ = student.class_info
    if not branch or not class_:
        return []

    point_rows = []
    for alloc in student.subject_allocations:
        subject = alloc.subject
        if not subject:
            continue

        exam_paper = (
            ExamPaper.query
            .filter_by(
                exam_id=exam.id,
                branch_id=branch.id,
                class_id=class_.id,
                stream=student.stream,
                subject_id=subject.id,
            )
            .first()
        )
        if not exam_paper:
            continue

        mark = (
            StudentExamMark.query
            .filter_by(
                exam_paper_id=exam_paper.id,
                student_id=student.id,
            )
            .first()
        )
        if not mark:
            continue

        _, points = resolve_844_grade(mark.marks, subject.category)
        point_rows.append(
            {
                "points": points,
                "category": subject.category,
            }
        )

    return point_rows


def get_student_844_exam_trend(student, current_exam_id, previous_count=3):
    """
    Return recent 8-4-4 exam summaries for trend display on report cards.
    Includes the current exam and up to `previous_count` earlier exams.
    """
    class_ = student.class_info
    if not class_ or not is_844_form(normalize_form_name(class_.grade_form)):
        return []

    exam_rows = (
        db.session.query(Exam)
        .join(ExamPaper, ExamPaper.exam_id == Exam.id)
        .join(StudentExamMark, StudentExamMark.exam_paper_id == ExamPaper.id)
        .filter(
            StudentExamMark.student_id == student.id,
            ExamPaper.branch_id == student.branch_id,
            ExamPaper.class_id == student.class_id,
        )
        .distinct()
        .all()
    )

    eligible_exams = list(exam_rows)
    if not eligible_exams:
        return []

    eligible_exams.sort(key=_exam_chronological_key)
    current_index = next(
        (idx for idx, exam in enumerate(eligible_exams) if exam.id == current_exam_id),
        None,
    )
    if current_index is None:
        return []

    start_index = max(0, current_index - previous_count)
    selected_exams = eligible_exams[start_index: current_index + 1]

    trend = []
    for exam in selected_exams:
        point_rows = _collect_844_point_rows(student, exam)
        if not point_rows:
            continue
        aggregate = compute_844_aggregate(point_rows)
        trend.append(
            {
                "exam_id": exam.id,
                "exam_name": exam.name,
                "term": exam.term,
                "year": exam.year,
                "label": f"{exam.name} T{exam.term} {exam.year}",
                "total_points": aggregate["total_points"],
                "grade": aggregate["mean_grade"],
                "is_current": exam.id == current_exam_id,
            }
        )

    return trend


def _stream_key(stream):
    if stream is None:
        return ""
    return str(stream).strip()


def _resolve_class_teacher(class_teachers_by_stream, student, stream=None):
    for candidate in (stream, getattr(student, "stream", None), ""):
        teacher = class_teachers_by_stream.get(_stream_key(candidate))
        if teacher:
            return teacher
    return None


def _build_844_class_context(branch_id, class_id, exam_id, students):
    """Pre-load marks, papers, lessons, teachers, and trend data for a class."""
    branch = Branch.query.get(branch_id)
    class_ = BranchClasses.query.get(class_id)
    exam = Exam.query.get(exam_id)
    school_logo = build_static_image_path(branch.logo) if branch and branch.logo else None
    school_logo_data_uri = build_pdf_image_data_uri(school_logo) if school_logo else None

    mark_rows = (
        db.session.query(StudentExamMark, ExamPaper, Subject)
        .join(ExamPaper, StudentExamMark.exam_paper_id == ExamPaper.id)
        .join(Subject, ExamPaper.subject_id == Subject.id)
        .filter(
            ExamPaper.exam_id == exam_id,
            ExamPaper.branch_id == branch_id,
            ExamPaper.class_id == class_id,
        )
        .all()
    )

    marks_by_student_subject = {}
    papers_by_stream_subject = {}
    for mark, paper, subject in mark_rows:
        marks_by_student_subject[(mark.student_id, subject.id)] = mark.marks
        papers_by_stream_subject[(_stream_key(paper.stream), subject.id)] = paper

    lessons = (
        Lesson.query
        .filter_by(branch_id=branch_id, class_id=class_id)
        .options(joinedload(Lesson.teacher))
        .all()
    )
    lessons_by_stream_subject = {
        (_stream_key(lesson.stream), lesson.subject_id): lesson for lesson in lessons
    }

    class_teachers = (
        ClassTeacher.query
        .filter_by(branch_id=branch_id, class_id=class_id)
        .options(joinedload(ClassTeacher.teacher))
        .all()
    )
    class_teachers_by_stream = {
        _stream_key(ct.stream): ct for ct in class_teachers
    }

    student_ids = [student.id for student in students]
    marks_by_student_exam_subject = defaultdict(lambda: defaultdict(dict))
    exams_by_id = {}

    if student_ids:
        trend_rows = (
            db.session.query(StudentExamMark, ExamPaper, Exam, Subject)
            .join(ExamPaper, StudentExamMark.exam_paper_id == ExamPaper.id)
            .join(Exam, ExamPaper.exam_id == Exam.id)
            .join(Subject, ExamPaper.subject_id == Subject.id)
            .filter(
                StudentExamMark.student_id.in_(student_ids),
                ExamPaper.branch_id == branch_id,
                ExamPaper.class_id == class_id,
            )
            .all()
        )

        for mark, paper, exam_row, subject in trend_rows:
            exams_by_id[exam_row.id] = exam_row
            marks_by_student_exam_subject[mark.student_id][exam_row.id][subject.id] = {
                "marks": mark.marks,
                "category": subject.category,
            }

    return {
        "branch": branch,
        "class_": class_,
        "exam": exam,
        "school_logo": school_logo,
        "school_logo_data_uri": school_logo_data_uri,
        "marks_by_student_subject": marks_by_student_subject,
        "papers_by_stream_subject": papers_by_stream_subject,
        "lessons_by_stream_subject": lessons_by_stream_subject,
        "class_teachers_by_stream": class_teachers_by_stream,
        "marks_by_student_exam_subject": marks_by_student_exam_subject,
        "exams_by_id": exams_by_id,
        "previous_by_student": previous_844_subject_marks(student_ids, exam_id),
    }


def _exam_trend_from_cache(student, current_exam_id, ctx, previous_count=3):
    class_ = ctx.get("class_") or student.class_info
    if not class_ or not is_844_form(normalize_form_name(class_.grade_form)):
        return []

    student_exams = ctx["marks_by_student_exam_subject"].get(student.id, {})
    if not student_exams:
        return []

    eligible_exams = [
        ctx["exams_by_id"][exam_id]
        for exam_id in student_exams
        if exam_id in ctx["exams_by_id"]
    ]
    if not eligible_exams:
        return []

    eligible_exams.sort(key=_exam_chronological_key)
    current_index = next(
        (idx for idx, exam in enumerate(eligible_exams) if exam.id == current_exam_id),
        None,
    )
    if current_index is None:
        return []

    start_index = max(0, current_index - previous_count)
    selected_exams = eligible_exams[start_index: current_index + 1]

    trend = []
    for exam in selected_exams:
        point_rows = []
        exam_subjects = student_exams.get(exam.id, {})
        for entry in exam_subjects.values():
            _, points = resolve_844_grade(entry["marks"], entry["category"])
            point_rows.append(
                {
                    "points": points,
                    "category": entry["category"],
                }
            )

        if not point_rows:
            continue

        aggregate = compute_844_aggregate(point_rows)
        trend.append(
            {
                "exam_id": exam.id,
                "exam_name": exam.name,
                "term": exam.term,
                "year": exam.year,
                "label": f"{exam.name} T{exam.term} {exam.year}",
                "total_points": aggregate["total_points"],
                "grade": aggregate["mean_grade"],
                "is_current": exam.id == current_exam_id,
            }
        )

    return trend


# =========================================================
# SINGLE STUDENT REPORT WITH AGGREGATE RULE
# =========================================================
def generate_student_report(student: Student, exam: Exam, ctx=None, stream_override=None):
    if ctx is None:
        branch = student.branch
        class_ = student.class_info
    else:
        branch = ctx["branch"]
        class_ = ctx["class_"]
        exam = ctx["exam"]

    normalized_form = normalize_form_name(class_.grade_form)

    if not is_844_form(normalized_form):
        raise ValueError("This report generator is for Form 3 & 4 only")

    lookup_stream = student.stream if stream_override is None else stream_override
    stream_key = _stream_key(lookup_stream)

    if ctx is None:
        class_teacher_query = ClassTeacher.query.filter_by(
            branch_id=branch.id,
            class_id=class_.id
        )

        if lookup_stream:
            class_teacher_query = class_teacher_query.filter_by(stream=lookup_stream)
        else:
            class_teacher_query = class_teacher_query.filter(
                or_(
                    ClassTeacher.stream.is_(None),
                    ClassTeacher.stream == ""
                )
            )

        class_teacher = class_teacher_query.first()
    else:
        class_teacher = _resolve_class_teacher(
            ctx["class_teachers_by_stream"], student, lookup_stream
        )

    from .promotion import uses_current_subjects

    report_subjects = []
    seen_subject_ids = set()
    if uses_current_subjects(student, class_.id):
        for alloc in student.subject_allocations:
            subject = alloc.subject
            if subject and subject.id not in seen_subject_ids:
                report_subjects.append(subject)
                seen_subject_ids.add(subject.id)

    if ctx is not None:
        for student_id_key, subject_id in ctx["marks_by_student_subject"]:
            if student_id_key != student.id or subject_id in seen_subject_ids:
                continue
            subject = Subject.query.get(subject_id)
            if subject:
                report_subjects.append(subject)
                seen_subject_ids.add(subject_id)

    subjects = []
    all_subject_points = []
    if ctx is None:
        prior_exam = previous_844_subject_marks([student.id], exam.id).get(student.id) or {}
    else:
        prior_exam = (ctx.get("previous_by_student") or {}).get(student.id) or {}
    prior_subjects = prior_exam.get("subjects") or {}

    report_subjects.sort(key=lambda item: form34_report_subject_sort_key(item.name))

    for subject in report_subjects:
        marks = None
        lesson = None
        current_out_of = 100

        if ctx is None:
            exam_paper = (
                ExamPaper.query
                .filter_by(
                    exam_id=exam.id,
                    branch_id=branch.id,
                    class_id=class_.id,
                    stream=lookup_stream,
                    subject_id=subject.id,
                )
                .first()
            )
            if not exam_paper:
                exam_paper = (
                    ExamPaper.query
                    .filter_by(
                        exam_id=exam.id,
                        branch_id=branch.id,
                        class_id=class_.id,
                        subject_id=subject.id,
                    )
                    .first()
                )

            if exam_paper:
                current_out_of = exam_paper.marks_out_of or 100
                mark = (
                    StudentExamMark.query
                    .filter_by(
                        exam_paper_id=exam_paper.id,
                        student_id=student.id,
                    )
                    .first()
                )
                if mark:
                    marks = mark.marks

            lesson = (
                Lesson.query
                .filter_by(
                    branch_id=branch.id,
                    class_id=class_.id,
                    stream=lookup_stream,
                    subject_id=subject.id,
                )
                .first()
            )
            if not lesson:
                lesson = (
                    Lesson.query
                    .filter_by(
                        branch_id=branch.id,
                        class_id=class_.id,
                        subject_id=subject.id,
                    )
                    .first()
                )
        else:
            paper = _paper_for_subject(
                ctx["papers_by_stream_subject"], stream_key, subject.id
            )
            if paper:
                current_out_of = paper.marks_out_of or 100
                marks = ctx["marks_by_student_subject"].get((student.id, subject.id))

            lesson = _lesson_for_subject(
                ctx["lessons_by_stream_subject"], stream_key, subject.id
            )

        teacher = lesson.teacher if lesson else None
        prior_subject = prior_subjects.get(subject.id) or {}
        change = _change_label(marks, current_out_of, prior_subject.get("percent"))
        if marks is None:
            grade, points, comment = None, None, None
        else:
            grade, points = resolve_844_grade(marks, subject.category)
            comment = subject_comment(grade)
            all_subject_points.append({
                "subject": subject.name,
                "points": points,
                "category": subject.category,
            })

        subjects.append({
            "subject": subject.name,
            "code": subject.code,
            "category": subject.category,
            "marks": marks,
            "grade": grade,
            "points": points,
            "teacher": teacher.fullname if teacher else None,
            "teacher_initials": teacher_initials(teacher),
            "comment": comment,
            "previous_marks": prior_subject.get("marks"),
            "previous_out_of": prior_subject.get("out_of"),
            "change": change,
        })

    # ==========================
    # AGGREGATE POINT CALCULATION
    # Unmarked subjects are omitted so missing papers never count as 0.
    # ==========================
    aggregate = compute_844_aggregate(all_subject_points)
    total_points = aggregate["total_points"]
    final_grade = aggregate["mean_grade"]

    # ==========================
    # MEAN SCORE (scored subjects only)
    # ==========================
    scored_marks = [row["marks"] for row in subjects if row["marks"] is not None]
    mean_score = round(sum(scored_marks) / len(scored_marks), 2) if scored_marks else None

    if ctx is None:
        school_logo = build_pdf_image_data_uri(
            build_static_image_path(branch.logo) if branch.logo else None
        )
        exam_trend = get_student_844_exam_trend(student, exam.id)
        passport_path = build_pdf_image_data_uri(build_passport_path(student))
    else:
        school_logo = ctx.get("school_logo_data_uri")
        exam_trend = _exam_trend_from_cache(student, exam.id, ctx)
        passport_path = build_pdf_image_data_uri(build_passport_path(student))

    return {
        "student_id": student.id,
        "passport_path": passport_path,
        "name": student.fullname.upper(),
        "admission_number": student.admission_number,
        "gender": student.gender,
        "class": normalized_form,
        "stream": lookup_stream,
        "exam": {
            "id": exam.id,
            "name": exam.name,
            "year": exam.year,
            "term": exam.term,
        },
        "subjects": subjects,
        "previous_exam_name": prior_exam.get("name"),
        "summary": {
            "total_points": total_points,
            "mean_score": mean_score,
            "final_grade": final_grade,
            "remarks": performance_remark(final_grade) if scored_marks else None,
        },
        "class_teacher": class_teacher.teacher.fullname if class_teacher and class_teacher.teacher else None,
        "school_logo": school_logo,
        "branch_name": branch.branch_name.upper(),
        "exam_trend": exam_trend,
    }


def generate_class_reports(
    branch_id,
    class_id,
    stream,
    exam_id,
    include_student_id=None,
    skip_without_marks=False,
):
    exam = Exam.query.get(exam_id)
    include_id = int(include_student_id) if include_student_id else None

    all_students = load_class_students_for_report(
        branch_id,
        class_id,
        include_student_id=include_student_id,
        exam_id=exam_id,
    )
    if skip_without_marks:
        sat_ids = student_ids_who_sat_exam(branch_id, class_id, exam_id)
        if include_id and include_id not in sat_ids:
            raise NoExamMarks("This learner has no marks for this exam.")
        all_students = [learner for learner in all_students if learner.id in sat_ids]
        if not all_students:
            raise NoExamMarks("No learner has marks for this exam.")

    ctx = _build_844_class_context(branch_id, class_id, exam_id, all_students)
    sitting_streams = (
        sitting_stream_by_student(branch_id, class_id, exam_id)
        if include_id else {}
    )
    rank_stream = stream
    if include_id and stream in (None, ""):
        rank_stream = sitting_streams.get(include_id)

    all_reports = []
    for s in all_students:
        stream_override = None
        if include_id:
            # Use the stream they sat in, including blank, so we never
            # fall back to a classmate's current (post-move) stream.
            stream_override = sitting_streams.get(s.id, "")
            if s.id == include_id and rank_stream not in (None, ""):
                stream_override = rank_stream
        elif getattr(s, "loaded_from_enrollment", False):
            stream_override = s.roster_stream or ""
        all_reports.append(
            generate_student_report(s, exam, ctx, stream_override=stream_override)
        )

    # -----------------------------
    # General ranking (across all streams)
    # -----------------------------
    all_reports.sort(
        key=lambda r: exam_rank_sort_key(
            r["summary"]["total_points"], r.get("name"), r.get("student_id")
        )
    )
    for idx, r in enumerate(all_reports, start=1):
        r["summary"]["general_position"] = idx
        r["summary"]["general_out_of"] = len(all_reports)

    # -----------------------------
    # Stream ranking (within the given stream)
    # -----------------------------
    stream_reports = [
        r for r in all_reports
        if _stream_key(r["stream"]) == _stream_key(rank_stream)
    ]
    if include_id and not any(r["student_id"] == include_id for r in stream_reports):
        stream_reports.extend(
            r for r in all_reports if r["student_id"] == include_id
        )
    stream_reports.sort(
        key=lambda r: exam_rank_sort_key(
            r["summary"]["total_points"], r.get("name"), r.get("student_id")
        )
    )
    for idx, r in enumerate(stream_reports, start=1):
        r["summary"]["position"] = idx
        r["summary"]["out_of"] = len(stream_reports)
        r["summary"]["final_grade"] = aggregate_to_final_grade(r["summary"]["total_points"])
        if r["summary"].get("mean_score") is not None:
            r["summary"]["remarks"] = performance_remark(r["summary"]["final_grade"])

    return stream_reports


def compute_class_exam_rankings(branch_id, class_id, exam_id, include_student_id=None):
    """
    Lightweight class rankings for 8-4-4 exams.
    Returns a dict keyed by student_id with stream/overall positions.
    """
    from collections import defaultdict

    students = load_class_students_for_report(
        branch_id,
        class_id,
        include_student_id=include_student_id,
        exam_id=exam_id,
    )
    sitting_streams = (
        sitting_stream_by_student(branch_id, class_id, exam_id)
        if include_student_id else {}
    )

    mark_rows = (
        db.session.query(StudentExamMark, ExamPaper, Subject)
        .join(ExamPaper, StudentExamMark.exam_paper_id == ExamPaper.id)
        .join(Subject, ExamPaper.subject_id == Subject.id)
        .filter(
            ExamPaper.exam_id == exam_id,
            ExamPaper.branch_id == branch_id,
            ExamPaper.class_id == class_id,
        )
        .all()
    )

    mark_by_student_subject = {}
    for mark, paper, subject in mark_rows:
        mark_by_student_subject[(mark.student_id, subject.id)] = {
            "marks": mark.marks,
            "category": subject.category,
        }

    summaries = []
    for student in students:
        point_rows = []
        seen_subject_ids = set()
        for alloc in student.subject_allocations:
            if not alloc.subject_id:
                continue
            entry = mark_by_student_subject.get((student.id, alloc.subject_id))
            if not entry:
                continue
            _, points = resolve_844_grade(entry["marks"], entry["category"])
            point_rows.append(
                {
                    "points": points,
                    "category": entry["category"],
                }
            )
            seen_subject_ids.add(alloc.subject_id)

        for (sid, subject_id), entry in mark_by_student_subject.items():
            if sid != student.id or subject_id in seen_subject_ids:
                continue
            _, points = resolve_844_grade(entry["marks"], entry["category"])
            point_rows.append(
                {
                    "points": points,
                    "category": entry["category"],
                }
            )
            seen_subject_ids.add(subject_id)

        agg = compute_844_aggregate(point_rows)
        summaries.append(
            {
                "student_id": student.id,
                "name": student.fullname or "",
                "stream": sitting_streams.get(student.id, "")
                if include_student_id
                else student.stream,
                "total_points": agg["total_points"],
            }
        )

    summaries.sort(
        key=lambda row: exam_rank_sort_key(
            row["total_points"], row.get("name"), row["student_id"]
        )
    )
    ranking_map = {}
    class_total = len(summaries)

    for position, row in enumerate(summaries, start=1):
        ranking_map[row["student_id"]] = {
            "overall_position": position,
            "overall_total": class_total,
            "stream_position": None,
            "stream_total": None,
        }

    stream_groups = defaultdict(list)
    for row in summaries:
        stream_groups[row["stream"]].append(row)

    for group in stream_groups.values():
        group.sort(
            key=lambda item: exam_rank_sort_key(
                item["total_points"], item.get("name"), item["student_id"]
            )
        )
        stream_total = len(group)
        for position, row in enumerate(group, start=1):
            ranking_map[row["student_id"]]["stream_position"] = position
            ranking_map[row["student_id"]]["stream_total"] = stream_total

    return ranking_map
