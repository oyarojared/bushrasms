from datetime import datetime

from ..bushra.modals.branches_db import Branch, BranchClasses
from ..bushra.modals.messages_db import StaffMessage
from ..bushra.modals.parent_notices_db import ParentNoticeRecipient
from ..bushra.modals.parents_db import Parent
from ..bushra.modals.staff_db import Teacher
from ..bushra.modals.students_db import Student
from ..bushra.modules.admin.services.parent_notices import (
    MessageError,
    open_notice,
    send_notice,
    unread_count,
)
from ..bushra.modules.admin.services.parents import sync_parent_for_student
from ..bushra.modules.admin.utils.teacher_utils import hash_staff_password


def _school(db, name="Primary", code="PN001"):
    branch = Branch(
        branch_name=name,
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
        streams=["A", "B"],
        class_year="2026",
    )
    other = BranchClasses(
        branch_id=branch.id,
        grade_form="Grade 5",
        streams=["A"],
        class_year="2026",
    )
    db.session.add_all([school_class, other])
    db.session.flush()
    return branch, school_class, other


def _teacher(db, branch, phone, fullname, username, is_admin=False):
    teacher = Teacher(
        branch_id=branch.id,
        employer="BOM",
        fullname=fullname,
        gender="F",
        title="Mrs",
        phone=phone,
        username=username,
        password_hash=hash_staff_password("secret12"),
        is_admin=is_admin,
    )
    db.session.add(teacher)
    db.session.flush()
    return teacher


def _learner(db, branch, school_class, name, admission, phone, stream="A"):
    student = Student(
        fullname=name,
        gender="Female",
        admission_number=admission,
        branch_id=branch.id,
        class_id=school_class.id,
        stream=stream,
        parent_fullname="Amina Otieno",
        parent_phone=phone,
    )
    db.session.add(student)
    db.session.flush()
    sync_parent_for_student(student)
    return student


def test_school_notice_reaches_each_parent_once(app, db):
    branch, grade4, grade5 = _school(db)
    admin = _teacher(db, branch, "0711000001", "Admin One", "admin01", is_admin=True)
    _learner(db, branch, grade4, "Asha", 1, "0712345678", "A")
    _learner(db, branch, grade4, "Baraka", 2, "0712345678", "B")
    _learner(db, branch, grade5, "Chao", 3, "0722000000", "A")
    db.session.commit()

    notice = send_notice(
        admin,
        branch_id=branch.id,
        audience="school",
        title="Fee day",
        body="Bring the balance on Friday.",
    )
    assert notice.audience_label == "All parents at Primary"
    assert len(notice.recipients) == 2
    assert StaffMessage.query.count() == 0
    parents = {row.parent_id: row for row in notice.recipients}
    amina = Parent.query.filter_by(phone="254712345678").one()
    assert unread_count(amina) == 1
    opened = open_notice(amina, parents[amina.id].id)
    assert opened.opened_at is not None
    assert unread_count(amina) == 0


def test_class_and_learner_notices_stay_in_that_group(app, db):
    branch, grade4, grade5 = _school(db, name="Hilltop", code="PN002")
    admin = _teacher(db, branch, "0711000002", "Admin Two", "admin02", is_admin=True)
    _learner(db, branch, grade4, "Asha", 11, "0711111111", "A")
    _learner(db, branch, grade5, "Chao", 12, "0722222222", "A")
    finished = _learner(db, branch, grade4, "Done", 13, "0733333333", "A")
    finished.enrollment_status = "completed"
    db.session.commit()

    class_notice = send_notice(
        admin,
        branch_id=branch.id,
        audience="class",
        class_value=f"{grade4.id}|A",
        title="Trip",
        body="Wear sports shoes.",
    )
    assert [row.parent.phone for row in class_notice.recipients] == ["254711111111"]

    learner = Student.query.filter_by(admission_number=12).one()
    one = send_notice(
        admin,
        branch_id=branch.id,
        audience="learner",
        class_value=f"{grade5.id}|A",
        student_id=learner.id,
        title="Clinic",
        body="Come for the form.",
    )
    assert one.audience_label == "Chao's parent"
    assert [row.parent.phone for row in one.recipients] == ["254722222222"]


def test_a_stored_parent_phone_is_linked_when_the_notice_is_sent(app, db):
    branch, grade4, _grade5 = _school(db, name="Lakeside", code="PN005")
    admin = _teacher(db, branch, "0711000005", "Admin Five", "admin05", is_admin=True)
    db.session.add(
        Student(
            fullname="Asha",
            gender="Female",
            admission_number=41,
            branch_id=branch.id,
            class_id=grade4.id,
            stream="A",
            parent_fullname="Amina Otieno",
            parent_phone="0712345678",
        )
    )
    db.session.commit()
    assert Parent.query.count() == 0

    notice = send_notice(
        admin,
        branch_id=branch.id,
        audience="class",
        class_value=f"{grade4.id}|A",
        title="Meeting",
        body="Come at 4.",
    )
    assert [row.parent.phone for row in notice.recipients] == ["254712345678"]


def test_a_short_parent_phone_does_not_count_as_a_portal_account(app, db):
    branch, grade4, _grade5 = _school(db, name="Ridge", code="PN006")
    admin = _teacher(db, branch, "0711000006", "Admin Six", "admin06", is_admin=True)
    db.session.add(
        Student(
            fullname="Asha",
            gender="Female",
            admission_number=51,
            branch_id=branch.id,
            class_id=grade4.id,
            stream="A",
            parent_fullname="Amina Otieno",
            parent_phone="07",
        )
    )
    db.session.commit()
    try:
        send_notice(
            admin,
            branch_id=branch.id,
            audience="school",
            title="Meeting",
            body="Come at 4.",
        )
    except MessageError as error:
        assert "full mobile number" in str(error)
    else:
        raise AssertionError("A short parent phone was treated as a portal account.")


def test_sent_time_is_shown_in_nairobi(app, db, client):
    branch, grade4, _grade5 = _school(db, name="Clock School", code="PN007")
    admin = _teacher(db, branch, "0711000007", "Admin Seven", "admin07", is_admin=True)
    _learner(db, branch, grade4, "Asha", 71, "0712345678")
    db.session.commit()
    notice = send_notice(
        admin,
        branch_id=branch.id,
        audience="school",
        title="Assembly",
        body="Line up at the gate.",
    )
    notice.created_at = datetime(2026, 12, 9, 6, 56)
    db.session.commit()

    logged_in = client.post(
        "/auth/login",
        data={"username": "admin07", "password": "secret12"},
    )
    assert logged_in.status_code == 302
    sent = client.get("/admin/messages?tab=sent&to=parents")
    assert b"09 Dec 2026, 09:56" in sent.data
    client.get("/auth/logout")

    client.post(
        "/auth/parent-login",
        data={"phone": "0712345678", "pin": "5678"},
    )
    recipient = ParentNoticeRecipient.query.one()
    detail = client.get(f"/auth/parent/notices/{recipient.id}")
    assert b"09 Dec 2026, 09:56" in detail.data
    listing = client.get("/auth/parent/notices")
    assert b"09 Dec 2026" in listing.data


def test_a_teacher_cannot_send_a_parent_notice(app, db):
    branch, grade4, _grade5 = _school(db, name="Riverside", code="PN003")
    teacher = _teacher(db, branch, "0711000003", "Teacher", "teacher1", is_admin=False)
    _learner(db, branch, grade4, "Asha", 21, "0712345678")
    db.session.commit()
    try:
        send_notice(
            teacher,
            branch_id=branch.id,
            audience="school",
            title="Hello",
            body="This should not send.",
        )
    except MessageError as error:
        assert "cannot send" in str(error)
    else:
        raise AssertionError("A teacher was able to message parents.")


def test_parent_portal_shows_and_opens_a_notice(app, db, client):
    branch, grade4, _grade5 = _school(db, name="Valley", code="PN004")
    admin = _teacher(db, branch, "0711000004", "Admin Four", "admin04", is_admin=True)
    _learner(db, branch, grade4, "Asha", 31, "0712345678")
    db.session.commit()

    logged_in = client.post(
        "/auth/login",
        data={"username": "admin04", "password": "secret12"},
    )
    assert logged_in.status_code == 302
    page = client.get("/admin/messages?tab=compose")
    assert b"Parents at this school" in page.data
    assert b"Parent notices" not in page.data
    sent = client.post(
        "/admin/messages",
        data={
            "branch_id": branch.id,
            "audience": "parents_school",
            "title": "Sports day",
            "body": "Arrive by 8.",
        },
        follow_redirects=True,
    )
    assert b"Notice sent to parents." in sent.data
    client.get("/auth/logout")

    client.post(
        "/auth/parent-login",
        data={"phone": "0712345678", "pin": "5678"},
    )
    child = client.get("/auth/parent/children/%s" % Student.query.filter_by(admission_number=31).one().id)
    assert b"1 unopened notification" in child.data
    assert b"Sports day" not in child.data
    assert b"parent-notice-count" in child.data
    notices = client.get("/auth/parent/notices")
    assert b"Sports day" in notices.data
    assert b"unopened notification" not in notices.data
    amina = Parent.query.filter_by(phone="254712345678").one()
    recipient = ParentNoticeRecipient.query.filter_by(parent_id=amina.id).one()
    detail = client.get(f"/auth/parent/notices/{recipient.id}")
    assert b"Arrive by 8." in detail.data
    db.session.expire_all()
    assert unread_count(Parent.query.get(amina.id)) == 0
    opened = client.get("/auth/parent/children/%s" % Student.query.filter_by(admission_number=31).one().id)
    assert b"unopened notification" not in opened.data
    assert b"parent-notice-count" not in opened.data
    kept = client.get("/auth/parent/notices")
    assert b"Sports day" in kept.data
