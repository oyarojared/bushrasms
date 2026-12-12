from ..bushra.modals.branches_db import Branch, BranchClasses
from ..bushra.modals.staff_db import Teacher
from ..bushra.modals.subjects_db import Lesson, Subject


def _school(db):
    branch = Branch(
        branch_name="Delete School",
        school_code="DL001",
        branch_manager="Head",
        branch_level="primary",
        school_gender="Co-ed",
        school_type="Day",
        email="dl001@example.com",
    )
    db.session.add(branch)
    db.session.flush()
    school_class = BranchClasses(
        branch_id=branch.id,
        grade_form="Grade 7",
        streams=["A"],
        class_year="2026",
    )
    db.session.add(school_class)
    db.session.flush()
    return branch, school_class


def _teacher(db, branch, name, phone, username):
    teacher = Teacher(
        branch_id=branch.id,
        employer="TSC",
        fullname=name,
        gender="F",
        title="Mrs.",
        phone=phone,
        username=username,
        password_hash="hashed",
        is_admin=True,
    )
    db.session.add(teacher)
    db.session.flush()
    return teacher


def _sign_in(client, teacher):
    with client.session_transaction() as sess:
        sess["_user_id"] = str(teacher.id)
        sess["_fresh"] = True


def test_a_teacher_with_subjects_is_kept_and_the_reason_is_shown(db, client):
    branch, school_class = _school(db)
    admin = _teacher(db, branch, "Head Teacher", "0711000001", "headteacher")
    teacher = _teacher(db, branch, "Amina Ali", "0711000002", "aminaali")
    subject = Subject(
        name="Mathematics",
        code="MATDL",
        category="Mathematics",
        is_examinable=True,
    )
    db.session.add(subject)
    db.session.flush()
    db.session.add(
        Lesson(
            branch_id=branch.id,
            class_id=school_class.id,
            stream="A",
            subject_id=subject.id,
            teacher_id=teacher.id,
        )
    )
    db.session.commit()
    _sign_in(client, admin)

    response = client.post(
        f"/admin/delete_teacher/{teacher.id}",
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b'id="teacherDeleteBlockedModal"' in response.data
    assert b"Cannot delete this teacher" in response.data
    assert b"Amina Ali" in response.data
    assert b"Class Setup" in response.data
    assert b"Assign teachers" in response.data
    assert b"Mathematics" not in response.data
    assert b"system error" not in response.data
    assert Teacher.query.get(teacher.id) is not None


def test_a_teacher_without_subjects_can_be_deleted(db, client):
    branch, _school_class = _school(db)
    admin = _teacher(db, branch, "Head Teacher", "0711000011", "headtwo")
    teacher = _teacher(db, branch, "Zahra Hassan", "0711000012", "zahrahassan")
    db.session.commit()
    _sign_in(client, admin)

    response = client.post(
        f"/admin/delete_teacher/{teacher.id}",
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"teacherDeleteBlockedModal" not in response.data
    assert b"Teacher deleted successfully." in response.data
    assert Teacher.query.get(teacher.id) is None
