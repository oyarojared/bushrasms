"""Report cards are built only for learners who have a mark on the exam."""

import pytest

from datetime import date

from .test_cbe_report_summary import _branch, _class
from ..bushra.modals.assessment_db import (
    Exam,
    ExamPaper,
    GradeGradingScheme,
    GradingBoundary,
    GradingScheme,
    GradingSystem,
    StudentExamMark,
)
from ..bushra.modals.students_db import Student
from ..bushra.modals.subjects_db import Subject
from ..bushra.modules.admin.services.grading_844 import generate_class_reports
from ..bushra.modules.admin.services.report import (
    MissingPerformanceLevels,
    NoExamMarks,
    get_report_card_data,
)
from ..bushra.modules.admin.services.report_pdf import build_report_bundle


def _subject(db, name, code):
    subject = Subject(name=name, code=code, category="MATHEMATICS")
    db.session.add(subject)
    db.session.flush()
    return subject


def _exam_paper(db, branch, school_class, subject):
    exam = Exam(name="End Term", year=2026, term="I")
    db.session.add(exam)
    db.session.flush()
    paper = ExamPaper(
        exam_id=exam.id,
        branch_id=branch.id,
        class_id=school_class.id,
        stream="A",
        subject_id=subject.id,
        marks_out_of=100,
    )
    db.session.add(paper)
    db.session.flush()
    return exam, paper


def _mark(db, paper, student, marks):
    db.session.add(
        StudentExamMark(exam_paper_id=paper.id, student_id=student.id, marks=marks)
    )
    db.session.flush()


def _learner(db, branch, school_class, name, admission):
    student = Student(
        fullname=name,
        admission_number=admission,
        branch_id=branch.id,
        class_id=school_class.id,
        stream="A",
        current_year=2026,
        gender="Male",
        date_of_admission=date(2026, 1, 10),
    )
    db.session.add(student)
    db.session.flush()
    return student


def _class_with_one_absent(db, grade_form):
    branch = _branch(db)
    school_class = _class(db, branch, grade_form)
    sat = _learner(db, branch, school_class, "Sat Well", 10)
    zero = _learner(db, branch, school_class, "Sat Zero", 11)
    absent = _learner(db, branch, school_class, "No Paper", 12)
    subject = _subject(db, f"Maths {grade_form}", f"M{school_class.id}")
    exam, paper = _exam_paper(db, branch, school_class, subject)
    _mark(db, paper, sat, 40)
    _mark(db, paper, zero, 0)
    db.session.commit()
    return branch, school_class, exam, sat, zero, absent


def test_cbe_report_skips_a_learner_with_no_mark(db):
    branch, school_class, exam, sat, zero, absent = _class_with_one_absent(db, "Grade 6")

    data = get_report_card_data(branch.id, school_class.id, exam.id)
    names = [row["fullname"] for row in data["students"]]

    assert names == ["SAT WELL", "SAT ZERO"]
    assert data["students"][0]["class_total"] == 2
    assert data["students"][0]["overall_position"] == 1
    assert absent.fullname.upper() not in names


def test_cbe_single_learner_with_no_mark_is_not_printed(db):
    branch, school_class, exam, _sat, _zero, absent = _class_with_one_absent(db, "Grade 7")

    with pytest.raises(NoExamMarks, match="no marks"):
        get_report_card_data(
            branch.id, school_class.id, exam.id, student_id=absent.id
        )


def test_844_report_cards_skip_a_learner_with_no_mark(db):
    branch, school_class, exam, sat, zero, absent = _class_with_one_absent(db, "Form 4")

    cards = generate_class_reports(
        branch.id, school_class.id, "A", exam.id, skip_without_marks=True
    )
    names = [row["name"] for row in cards]

    assert names == ["SAT WELL", "SAT ZERO"]
    assert cards[0]["summary"]["out_of"] == 2
    assert cards[0]["summary"]["general_out_of"] == 2
    assert absent.id not in {row["student_id"] for row in cards}

    bundle = build_report_bundle(branch.id, school_class.id, exam.id, stream="A")
    assert [row["student_id"] for row in bundle["report_data"]] == [sat.id, zero.id]


def test_cbe_class_download_requires_performance_levels(db):
    branch, school_class, exam, *_rest = _class_with_one_absent(db, "Grade 5")

    with pytest.raises(MissingPerformanceLevels, match="Grading & Rules"):
        build_report_bundle(branch.id, school_class.id, exam.id)


def test_cbe_class_download_runs_when_performance_levels_exist(db):
    branch, school_class, exam, *_rest = _class_with_one_absent(db, "Grade 4")
    system = GradingSystem(name="CBC", description="CBE")
    scheme = GradingScheme(system=system, name="Primary", is_active=True)
    db.session.add(scheme)
    db.session.flush()
    db.session.add(
        GradingBoundary(
            scheme_id=scheme.id,
            min_score=0,
            max_score=100,
            performance_level="ME",
            points=4,
            descriptor="Meets expectations",
        )
    )
    db.session.add(GradeGradingScheme(grade_id=school_class.id, scheme_id=scheme.id))
    db.session.commit()

    bundle = build_report_bundle(branch.id, school_class.id, exam.id)

    assert bundle["template"] == "academics/report_card.html"
    assert bundle["report_data"]["max_points"] == 4


def test_844_single_learner_with_no_mark_is_not_printed(db):
    branch, school_class, exam, _sat, _zero, absent = _class_with_one_absent(db, "Form 3")

    with pytest.raises(NoExamMarks, match="no marks"):
        build_report_bundle(
            branch.id,
            school_class.id,
            exam.id,
            stream="A",
            student_id=absent.id,
        )
