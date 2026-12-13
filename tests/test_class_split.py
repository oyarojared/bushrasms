from datetime import date

import pytest

from ..bushra.modals.assessment_db import Exam, ExamPaper, StudentExamMark
from ..bushra.modals.branches_db import Branch, BranchClasses
from ..bushra.modals.roll_call_db import RollCallMarker, RollCallRegister, RollCallSession
from ..bushra.modals.staff_db import ClassTeacher, Teacher
from ..bushra.modals.students_db import Student, StudentEnrollment
from ..bushra.modals.subjects_db import Lesson, Subject
from ..bushra.modules.admin.services.class_split import (
    ClassSplitError,
    exam_paper_for_stream,
    split_class,
)
from ..bushra.modules.admin.services.promotion import enrolled_students_query
from ..bushra.modules.admin.utils.teacher_utils import hash_staff_password


def _branch(db):
    branch = Branch(
        branch_name="Hill School",
        school_code="HS901",
        branch_manager="Head",
        branch_level="Mixed",
        school_gender="Co-ed",
        school_type="Day",
        email="hs901@example.com",
    )
    db.session.add(branch)
    db.session.flush()
    return branch


def _class(db, branch, streams=None):
    school_class = BranchClasses(
        branch_id=branch.id,
        grade_form="Grade 5",
        streams=streams,
        class_year="2026",
    )
    db.session.add(school_class)
    db.session.flush()
    return school_class


def _student(db, branch, school_class, fullname, admission_number, year=2026, status="active"):
    student = Student(
        fullname=fullname,
        admission_number=admission_number,
        branch_id=branch.id,
        class_id=school_class.id,
        stream=None,
        current_year=year,
        enrollment_status=status,
        gender="Female",
        date_of_admission=date(year, 1, 10),
    )
    db.session.add(student)
    db.session.flush()
    return student


def _enrollment(db, student, year, stream=None, status="active"):
    row = StudentEnrollment(
        student_id=student.id,
        branch_id=student.branch_id,
        year=year,
        class_id=student.class_id,
        stream=stream,
        status=status,
    )
    db.session.add(row)
    db.session.flush()
    return row


def _teacher(db, branch, phone, fullname, is_admin=False):
    teacher = Teacher(
        branch_id=branch.id,
        employer="TSC",
        fullname=fullname,
        gender="F",
        title="Ms.",
        phone=phone,
        username=f"user{phone[-4:]}",
        password_hash=hash_staff_password("secret12"),
        is_admin=is_admin,
    )
    db.session.add(teacher)
    db.session.flush()
    return teacher


def test_split_places_live_learners_and_keeps_history(db):
    branch = _branch(db)
    school_class = _class(db, branch)
    amina = _student(db, branch, school_class, "Amina Otieno", 10)
    baraka = _student(db, branch, school_class, "Baraka Njeri", 11)
    finished = _student(
        db, branch, school_class, "Finished Learner", 12, status="completed"
    )
    _enrollment(db, amina, 2025)
    _enrollment(db, baraka, 2025)
    _enrollment(db, amina, 2026)
    _enrollment(db, baraka, 2026)
    _enrollment(db, finished, 2026)

    teacher = _teacher(db, branch, "0710000091", "Math Teacher")
    subject = Subject(name="Split Math", code="SPM1", category="Sciences")
    db.session.add(subject)
    db.session.flush()
    lesson = Lesson(
        branch_id=branch.id,
        class_id=school_class.id,
        stream=None,
        subject_id=subject.id,
        teacher_id=teacher.id,
    )
    db.session.add(lesson)
    db.session.add(
        ClassTeacher(
            branch_id=branch.id,
            class_id=school_class.id,
            stream=None,
            teacher_id=teacher.id,
        )
    )
    db.session.add(
        RollCallMarker(
            branch_id=branch.id,
            class_id=school_class.id,
            stream="",
            teacher_id=teacher.id,
        )
    )
    session = RollCallSession(
        branch_id=branch.id,
        name="Morning",
        sort_order=1,
        weekdays=[0, 1, 2, 3, 4],
    )
    db.session.add(session)
    db.session.flush()
    register = RollCallRegister(
        branch_id=branch.id,
        class_id=school_class.id,
        stream="",
        session_id=session.id,
        session_name="Morning",
        class_name="Grade 5",
        register_date=date(2026, 3, 2),
    )
    db.session.add(register)
    exam = Exam(name="Opening", year=2026, term="I")
    db.session.add(exam)
    db.session.flush()
    paper = ExamPaper(
        exam_id=exam.id,
        branch_id=branch.id,
        class_id=school_class.id,
        stream=None,
        subject_id=subject.id,
        marks_out_of=100,
    )
    db.session.add(paper)
    db.session.flush()
    db.session.add(
        StudentExamMark(exam_paper_id=paper.id, student_id=amina.id, marks=72)
    )
    db.session.commit()

    result = split_class(
        school_class,
        "East",
        "West",
        [
            {"student_id": amina.id, "stream": "East"},
            {"student_id": baraka.id, "stream": "West"},
        ],
    )
    db.session.commit()

    assert result["placed"] == 2
    assert school_class.streams == ["East", "West"]
    assert amina.stream == "East"
    assert baraka.stream == "West"
    assert finished.stream is None

    assert StudentEnrollment.query.filter_by(student_id=amina.id, year=2025).one().stream is None
    assert StudentEnrollment.query.filter_by(student_id=amina.id, year=2026).one().stream == "East"
    assert StudentEnrollment.query.filter_by(student_id=baraka.id, year=2026).one().stream == "West"
    assert StudentEnrollment.query.filter_by(student_id=finished.id, year=2026).one().stream is None

    assert paper.stream is None
    saved = StudentExamMark.query.filter_by(exam_paper_id=paper.id, student_id=amina.id).one()
    assert saved.marks == 72
    assert ExamPaper.query.filter_by(class_id=school_class.id).count() == 1
    assert exam_paper_for_stream(
        exam.id, branch.id, school_class.id, subject.id, "East"
    ).id == paper.id
    assert register.stream == ""

    lessons = Lesson.query.filter_by(class_id=school_class.id).all()
    assert sorted((row.stream, row.subject_id) for row in lessons) == [
        ("East", subject.id),
        ("West", subject.id),
    ]
    teacher_streams = sorted(
        (row.stream or "")
        for row in ClassTeacher.query.filter_by(class_id=school_class.id).all()
    )
    assert teacher_streams == ["", "East", "West"]
    marker_streams = sorted(
        row.stream for row in RollCallMarker.query.filter_by(class_id=school_class.id).all()
    )
    assert marker_streams == ["", "East", "West"]

    past = enrolled_students_query(branch.id, school_class.id, 2025, stream="East").all()
    assert {student.id for student in past} == {amina.id, baraka.id}
    current_east = enrolled_students_query(
        branch.id, school_class.id, 2026, stream="East"
    ).all()
    assert [student.id for student in current_east] == [amina.id]
    missing = enrolled_students_query(
        branch.id, school_class.id, 2026, stream="North"
    ).all()
    assert missing == []


def test_split_rejects_a_class_that_already_has_streams(db):
    branch = _branch(db)
    school_class = _class(db, branch, streams=["North"])
    student = _student(db, branch, school_class, "Amina Otieno", 10)
    db.session.commit()

    with pytest.raises(ClassSplitError, match="already has streams"):
        split_class(
            school_class,
            "East",
            "West",
            [{"student_id": student.id, "stream": "East"}],
        )

    assert student.stream is None
    assert school_class.streams == ["North"]


def test_split_endpoint_rejects_a_teacher_who_is_not_an_admin(db, client):
    branch = _branch(db)
    school_class = _class(db, branch)
    student = _student(db, branch, school_class, "Amina Otieno", 31)
    teacher = _teacher(db, branch, "0710000094", "Plain Teacher")
    db.session.commit()

    with client.session_transaction() as sess:
        sess["_user_id"] = str(teacher.id)
        sess["_fresh"] = True
    denied = client.post(
        "/admin/grades/split",
        json={
            "branch_id": branch.id,
            "grade_id": school_class.id,
            "stream_a": "East",
            "stream_b": "West",
            "assignments": [{"student_id": student.id, "stream": "East"}],
        },
    )
    assert denied.status_code == 403
    assert student.stream is None
    assert school_class.streams is None


def test_split_endpoint_and_later_marks_stay_on_the_original_paper(db, client):
    branch = _branch(db)
    school_class = _class(db, branch)
    amina = _student(db, branch, school_class, "Amina Otieno", 21)
    baraka = _student(db, branch, school_class, "Baraka Njeri", 22)
    admin = _teacher(db, branch, "0710000092", "School Admin", is_admin=True)
    subject = Subject(name="Split English", code="SPE1", category="Languages")
    db.session.add(subject)
    db.session.flush()
    exam = Exam(name="Mid Term", year=2026, term="I")
    db.session.add(exam)
    db.session.flush()
    paper = ExamPaper(
        exam_id=exam.id,
        branch_id=branch.id,
        class_id=school_class.id,
        stream=None,
        subject_id=subject.id,
        marks_out_of=100,
    )
    db.session.add(paper)
    db.session.flush()
    db.session.add(
        StudentExamMark(exam_paper_id=paper.id, student_id=amina.id, marks=65)
    )
    db.session.commit()

    with client.session_transaction() as sess:
        sess["_user_id"] = str(admin.id)
        sess["_fresh"] = True
    roster = client.get(
        f"/admin/grades/{school_class.id}/split-roster?branch_id={branch.id}"
    )
    assert roster.status_code == 200
    assert {row["id"] for row in roster.get_json()["learners"]} == {amina.id, baraka.id}

    page = client.get("/admin/grades_forms")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'id="classSplitModal"' in html
    assert "Split class" in html
    assert "fetch_academic_data.js" in html

    created = client.post(
        "/admin/grades/split",
        json={
            "branch_id": branch.id,
            "grade_id": school_class.id,
            "stream_a": "East",
            "stream_b": "West",
            "assignments": [
                {"student_id": amina.id, "stream": "East"},
                {"student_id": baraka.id, "stream": "West"},
            ],
        },
    )
    assert created.status_code == 200
    db.session.refresh(amina)
    db.session.refresh(baraka)
    db.session.refresh(school_class)
    assert amina.stream == "East"
    assert baraka.stream == "West"
    assert school_class.streams == ["East", "West"]

    saved = client.post(
        "/admin/api/save-exam-marks",
        json={
            "exam_id": exam.id,
            "branch_id": branch.id,
            "class_id": school_class.id,
            "stream": "East",
            "subject_id": subject.id,
            "marks_out_of": 100,
            "marks": [{"student_id": baraka.id, "marks": 40}],
        },
    )
    assert saved.status_code == 200
    papers = ExamPaper.query.filter_by(class_id=school_class.id, subject_id=subject.id).all()
    assert len(papers) == 1
    assert papers[0].id == paper.id
    assert papers[0].stream is None
    marks = {
        row.student_id: row.marks
        for row in StudentExamMark.query.filter_by(exam_paper_id=paper.id).all()
    }
    assert marks == {amina.id: 65, baraka.id: 40}
