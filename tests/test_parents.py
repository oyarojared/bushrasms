from werkzeug.security import check_password_hash, generate_password_hash

from ..bushra.modals.assessment_db import Exam, ExamPaper, StudentExamMark
from ..bushra.modals.branches_db import Branch, BranchClasses
from ..bushra.modals.parents_db import Parent, ParentChild
from ..bushra.modals.students_db import Student, StudentSubjectAllocation
from ..bushra.modals.subjects_db import Subject
from ..bushra.modules.admin.services.parents import (
    canonical_parent_phone,
    ensure_parent_for_phone,
    include_missed_learning_areas,
    subject_chart,
    subjects_needing_attention,
    sync_parent_for_student,
)


def _school(db, code="PR001"):
    branch = Branch(
        branch_name="Primary",
        school_code=code,
        branch_manager="John Doe",
        branch_level="primary",
        branch_head="Mrs Smith",
        school_gender="Co-ed",
        school_type="Day",
        email=f"{code.lower()}@example.com",
    )
    db.session.add(branch)
    db.session.flush()
    school_class = BranchClasses(
        branch_id=branch.id,
        grade_form="Grade 4",
        streams=["A"],
        class_year="2026",
    )
    db.session.add(school_class)
    db.session.flush()
    return branch, school_class


def _learner(db, branch, school_class, name, admission, phone, parent_name="Amina Otieno"):
    student = Student(
        fullname=name,
        gender="Female",
        admission_number=admission,
        branch_id=branch.id,
        class_id=school_class.id,
        stream="A",
        parent_fullname=parent_name,
        parent_phone=phone,
    )
    db.session.add(student)
    db.session.flush()
    return student


def test_attention_follows_the_school_grades():
    cbe = {
        "is_844": False,
        "subjects": [
            {"subject_name": "Mathematics", "grade": "EE", "marks": 80, "marks_out_of": 100},
            {"subject_name": "English", "grade": "BE", "marks": 32, "marks_out_of": 80},
        ],
    }
    areas = subjects_needing_attention(cbe)
    assert [area["name"] for area in areas] == ["English"]
    assert areas[0]["note"] == "Below Expectation"
    assert areas[0]["marks"] == 32
    assert areas[0]["marks_out_of"] == 80
    chart = subject_chart(cbe)
    assert chart[0]["pct"] == 80
    assert chart[1]["pct"] == 40

    secondary = {
        "is_844": True,
        "subjects": [
            {"subject_name": "Biology", "grade": "C+", "marks": 55, "marks_out_of": 100},
            {"subject_name": "Chemistry", "grade": "D", "marks": 28, "marks_out_of": 100},
            {"subject_name": "Physics", "grade": "E", "marks": 12, "marks_out_of": 100},
        ],
    }
    assert [area["name"] for area in subjects_needing_attention(secondary)] == [
        "Chemistry",
        "Physics",
    ]


def test_equivalent_phone_formats_are_one_number():
    expected = "254712345678"
    assert canonical_parent_phone("0712345678") == expected
    assert canonical_parent_phone("712345678") == expected
    assert canonical_parent_phone("+254712345678") == expected
    assert canonical_parent_phone("2540712345678") == expected
    assert canonical_parent_phone("07") is None
    assert canonical_parent_phone("") is None
    assert canonical_parent_phone(712345678.0) == expected
    assert canonical_parent_phone("712345678.0") == expected
    assert canonical_parent_phone("7.12345678E+08") == expected
    assert canonical_parent_phone(254712345678) == expected


def test_sync_creates_last_four_pin_and_shares_siblings(app, db):
    branch, school_class = _school(db)
    older = _learner(db, branch, school_class, "Asha", 1, "0712345678")
    younger = _learner(db, branch, school_class, "Baraka", 2, "+254 712 345 678")

    assert sync_parent_for_student(older) == "created"
    assert sync_parent_for_student(younger) == "linked"
    db.session.commit()

    parents = Parent.query.all()
    assert len(parents) == 1
    assert parents[0].phone == "254712345678"
    assert check_password_hash(parents[0].pin_hash, "5678")
    assert ParentChild.query.count() == 2


def test_existing_pin_is_kept_and_blank_phone_unlinks(app, db):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Asha", 1, "0712345678")
    sync_parent_for_student(student)
    db.session.commit()
    parent = Parent.query.one()
    parent.pin_hash = generate_password_hash("9999")
    student.parent_fullname = "Amina Otieno"
    assert sync_parent_for_student(student) == "updated"
    db.session.commit()
    assert check_password_hash(Parent.query.one().pin_hash, "9999")

    student.parent_phone = ""
    assert sync_parent_for_student(student) == "removed"
    db.session.commit()
    assert Parent.query.count() == 0
    assert ParentChild.query.count() == 0


def test_unusable_phone_does_not_create_an_account(app, db):
    branch, school_class = _school(db)
    student = _learner(db, branch, school_class, "Asha", 1, "0712345678")
    sync_parent_for_student(student)
    student.parent_phone = "123"
    assert sync_parent_for_student(student) == "invalid"
    db.session.commit()
    assert ParentChild.query.count() == 0

    waiting = _learner(db, branch, school_class, "Baraka", 2, "07")
    assert sync_parent_for_student(waiting) == "invalid"
    db.session.commit()
    assert Parent.query.filter_by(phone="254712345678").count() == 0
    assert ensure_parent_for_phone("07") is None


def test_parent_login_opens_only_their_child(app, db, client):
    branch, school_class = _school(db)
    mine = _learner(db, branch, school_class, "Asha", 1, "0712345678")
    other = _learner(db, branch, school_class, "Other Child", 2, "0782000111", "Other Parent")
    sync_parent_for_student(mine)
    sync_parent_for_student(other)
    db.session.commit()

    page = client.get("/auth/parent-login")
    assert page.status_code == 200
    assert b"Parent Login" in page.data
    assert b"last 4 digits" in page.data

    bad = client.post(
        "/auth/parent-login",
        data={"phone": "0712345678", "pin": "0000"},
        follow_redirects=True,
    )
    assert b"not right" in bad.data

    logged_in = client.post(
        "/auth/parent-login",
        data={"phone": "254712345678", "pin": "5678"},
        follow_redirects=True,
    )
    assert logged_in.status_code == 200
    assert b"ASHA" in logged_in.data
    assert b"Other Child" not in logged_in.data
    assert b"No exam has been published" in logged_in.data

    hidden = client.get(f"/auth/parent/children/{other.id}")
    assert hidden.status_code == 404

    staff = client.get("/admin/admin_dash", follow_redirects=False)
    assert staff.status_code == 302
    assert "/auth/parent" in staff.headers["Location"]

    report = client.get(
        f"/auth/parent/children/{mine.id}/report?exam=1&grade=1&stream=A",
        follow_redirects=True,
    )
    assert b"not open for parents yet" in report.data


def test_a_removed_number_cannot_sign_in(app, db, client):
    branch, school_class = _school(db, code="PR441")
    student = _learner(db, branch, school_class, "Asha", 1, "0712345678")
    sync_parent_for_student(student)
    db.session.commit()
    client.post("/auth/parent-login", data={"phone": "0712345678", "pin": "5678"})

    student.parent_phone = ""
    assert sync_parent_for_student(student) == "removed"
    db.session.commit()

    page = client.get("/auth/parent", follow_redirects=True)
    assert b"Parent Login" in page.data
    assert b"No learner is linked" not in page.data

    again = client.post(
        "/auth/parent-login",
        data={"phone": "0712345678", "pin": "5678"},
        follow_redirects=True,
    )
    assert b"not right" in again.data
    assert b"ASHA" not in again.data


def test_a_replaced_number_retires_the_previous_one(app, db, client):
    branch, school_class = _school(db, code="PR442")
    student = _learner(db, branch, school_class, "Asha", 1, "0712345678")
    sync_parent_for_student(student)
    db.session.commit()

    student.parent_phone = "0799000111"
    assert sync_parent_for_student(student) == "created"
    db.session.commit()
    assert Parent.query.filter_by(phone="254712345678").count() == 0
    assert Parent.query.filter_by(phone="254799000111").count() == 1

    old = client.post(
        "/auth/parent-login",
        data={"phone": "0712345678", "pin": "5678"},
        follow_redirects=True,
    )
    assert b"not right" in old.data

    new = client.post(
        "/auth/parent-login",
        data={"phone": "0799000111", "pin": "0111"},
        follow_redirects=True,
    )
    assert b"ASHA" in new.data


def test_a_shared_number_stays_valid_for_the_other_child(app, db, client):
    branch, school_class = _school(db, code="PR443")
    older = _learner(db, branch, school_class, "Asha", 1, "0712345678")
    younger = _learner(db, branch, school_class, "Baraka", 2, "0712345678")
    sync_parent_for_student(older)
    sync_parent_for_student(younger)
    db.session.commit()

    older.parent_phone = ""
    assert sync_parent_for_student(older) == "removed"
    db.session.commit()
    assert Parent.query.count() == 1
    assert ParentChild.query.count() == 1

    page = client.post(
        "/auth/parent-login",
        data={"phone": "0712345678", "pin": "5678"},
        follow_redirects=True,
    )
    assert b"BARAKA" in page.data
    assert b"ASHA" not in page.data


def test_parent_downloads_only_a_published_report_card(app, db, client, monkeypatch):
    branch, school_class = _school(db)
    mine = _learner(db, branch, school_class, "Asha", 1, "0712345678")
    other = _learner(db, branch, school_class, "Other Child", 2, "0782000111", "Other Parent")
    sync_parent_for_student(mine)
    sync_parent_for_student(other)
    db.session.commit()
    client.post(
        "/auth/parent-login",
        data={"phone": "0712345678", "pin": "5678"},
    )

    blocked = client.get(
        f"/auth/parent/children/{mine.id}/report.pdf?exam=1&grade=1&stream=A",
        follow_redirects=True,
    )
    assert b"not open for parents yet" in blocked.data
    assert client.get(f"/auth/parent/children/{other.id}/report.pdf").status_code == 404

    sitting = {
        "exam_id": 5,
        "class_id": school_class.id,
        "stream": "A",
        "branch_id": branch.id,
    }
    monkeypatch.setattr(
        "bushrasms.bushra.modules.auth.routes.published_history",
        lambda student_id: [sitting],
    )
    seen = {}

    def fake_pdf(params):
        seen.update(params)
        return b"%PDF-1.4 parent", "Asha_assessment.pdf"

    monkeypatch.setattr(
        "bushrasms.bushra.modules.auth.routes.render_class_report_pdf",
        fake_pdf,
    )
    downloaded = client.get(
        f"/auth/parent/children/{mine.id}/report.pdf?exam=5&grade={school_class.id}&stream=A"
    )
    assert downloaded.status_code == 200
    assert downloaded.mimetype == "application/pdf"
    assert downloaded.data.startswith(b"%PDF")
    assert "Asha_assessment.pdf" in downloaded.headers["Content-Disposition"]
    assert seen["student_id"] == mine.id
    assert seen["exam_id"] == 5
    assert seen["class_id"] == school_class.id
    assert seen["branch_id"] == branch.id
    assert seen["include_ranking"] is True


def test_several_children_are_chosen_from_a_select(app, db, client):
    branch, school_class = _school(db)
    branch.motto = "Learn and lead"
    older = _learner(db, branch, school_class, "Asha", 1, "0712345678")
    younger = _learner(db, branch, school_class, "Baraka", 2, "0712345678")
    sync_parent_for_student(older)
    sync_parent_for_student(younger)
    db.session.commit()
    client.post("/auth/parent-login", data={"phone": "0712345678", "pin": "5678"})

    home = client.get("/auth/parent")
    assert b"PRIMARY" in home.data
    assert b"Learn and lead" in home.data
    assert b"Parent Portal" in home.data
    assert b"<select" in home.data
    assert b"Select a learner" in home.data
    assert b"parent-switch" not in home.data

    child = client.get(f"/auth/parent/children/{older.id}")
    assert b"<select" in child.data
    assert b"ASHA" in child.data
    assert b"BARAKA" in child.data
    assert b"parent-switch" not in child.data


def test_a_published_exam_is_listed_for_the_parent(app, db, client):
    branch, school_class = _school(db, code="PR881")
    student = _learner(db, branch, school_class, "Asha", 881, "0712000881")
    subject = Subject(
        name="Parent Portal Maths",
        code="PPM881",
        category="Mathematics",
        is_examinable=True,
    )
    db.session.add(subject)
    db.session.flush()
    exam = Exam(name="Opener", year=2026, term="I", results_published=False)
    db.session.add(exam)
    db.session.flush()
    paper = ExamPaper(
        exam_id=exam.id,
        branch_id=branch.id,
        class_id=school_class.id,
        stream="A",
        subject_id=subject.id,
        marks_out_of=50,
    )
    db.session.add(paper)
    db.session.flush()
    db.session.add(
        StudentExamMark(exam_paper_id=paper.id, student_id=student.id, marks=40)
    )
    sync_parent_for_student(student)
    db.session.commit()

    client.post("/auth/parent-login", data={"phone": "0712000881", "pin": "0881"})
    hidden = client.get(f"/auth/parent/children/{student.id}")
    assert b"No exam has been published" in hidden.data
    assert b"Opener" not in hidden.data

    exam.results_published = True
    db.session.commit()
    shown = client.get(f"/auth/parent/children/{student.id}")
    assert b"No exam has been published" not in shown.data
    assert b"Opener" in shown.data
    assert b"parent-exam" in shown.data


def test_publish_flag_does_not_change_the_lock(app, db):
    exam = Exam(name="Opener", year=2026, term="I", is_locked=True)
    db.session.add(exam)
    db.session.commit()
    assert exam.results_published is False

    exam.results_published = True
    db.session.commit()
    db.session.refresh(exam)
    assert exam.results_published is True
    assert exam.is_locked is True

    exam.results_published = False
    exam.is_locked = False
    db.session.commit()
    db.session.refresh(exam)
    assert exam.results_published is False
    assert exam.is_locked is False


def test_missed_learning_area_stays_on_the_report(app, db):
    branch, school_class = _school(db, code="PR880")
    student = _learner(db, branch, school_class, "Asha", 880, "0712000880")
    sat = Subject(
        name="Parent Portal English",
        code="PPE880",
        category="Languages",
        is_examinable=True,
    )
    missed = Subject(
        name="Parent Portal Art",
        code="PPA880",
        category="Creative Arts",
        is_examinable=True,
    )
    db.session.add_all([sat, missed])
    db.session.flush()
    db.session.add_all(
        [
            StudentSubjectAllocation(student_id=student.id, subject_id=sat.id),
            StudentSubjectAllocation(student_id=student.id, subject_id=missed.id),
        ]
    )
    exam = Exam(name="Opener", year=2026, term="I", results_published=True)
    db.session.add(exam)
    db.session.flush()
    db.session.add(
        ExamPaper(
            exam_id=exam.id,
            branch_id=branch.id,
            class_id=school_class.id,
            stream="A",
            subject_id=missed.id,
            marks_out_of=50,
        )
    )
    db.session.commit()
    db.session.refresh(student)

    sitting = {
        "exam_id": exam.id,
        "branch_id": branch.id,
        "class_id": school_class.id,
        "stream": "A",
        "is_844": False,
        "average": 40,
        "subjects": [
            {
                "subject_id": sat.id,
                "subject_name": sat.name,
                "marks": 40,
                "marks_out_of": 50,
                "grade": "ME",
            }
        ],
    }
    include_missed_learning_areas(student, sitting)

    assert [row["subject_name"] for row in sitting["subjects"]] == [
        "Parent Portal Art",
        "Parent Portal English",
    ]
    missed_row = sitting["subjects"][0]
    assert missed_row["marks"] is None
    assert missed_row["grade"] is None
    assert missed_row["marks_out_of"] == 50
    assert sitting["average"] == 40
    assert [point["name"] for point in subject_chart(sitting)] == [sat.name]
    assert subjects_needing_attention(sitting) == []
