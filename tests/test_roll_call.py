"""Roll call sessions belong to the school, and every saved learner has a status."""

from datetime import date, timedelta

import pytest
from flask import render_template

from ..bushra import create_app
from ..bushra import db as _db
from ..bushra.config import DevelopmentConfig
from ..bushra.modals.branches_db import Branch, BranchClasses
from ..bushra.modals.roll_call_db import (
    RollCallMark,
    RollCallMarker,
    RollCallRegister,
    RollCallSession,
    RollCallStatus,
)
from ..bushra.modals.staff_db import ClassTeacher, Teacher
from ..bushra.modals.students_db import Student
from ..bushra.modules.admin.services.roll_call import (
    RollCallError,
    assign_marker,
    can_mark,
    delete_session,
    ensure_setup,
    learner_attendance,
    learners_for,
    save_marks,
    save_session,
    sessions_for,
    set_locked,
    slots_for_user,
    today_board,
    class_totals,
    day_sheet,
    week_sheet,
    page_fit,
    student_attendance,
)
from ..bushra.modules.admin.utils.teacher_utils import hash_staff_password


@pytest.fixture()
def app(tmp_path, monkeypatch):
    uri = "sqlite:///" + str(tmp_path / "roll_call.db").replace("\\", "/")
    monkeypatch.setattr(DevelopmentConfig, "SQLALCHEMY_DATABASE_URI", uri)
    app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app.app_context():
        _db.create_all()
        yield app
        _db.session.remove()
        _db.drop_all()


@pytest.fixture
def db(app):
    return _db


@pytest.fixture()
def client(app):
    return app.test_client()


def _branch(db, name="Hill School", code="HS001"):
    branch = Branch(
        branch_name=name,
        school_code=code,
        branch_manager="Manager",
        branch_level="secondary",
        school_gender="Co-ed",
        school_type="Day",
        email=f"{code.lower()}@example.com",
    )
    db.session.add(branch)
    db.session.flush()
    return branch


def _class(db, branch, grade="Form 1", streams=None):
    school_class = BranchClasses(
        branch_id=branch.id,
        grade_form=grade,
        streams=streams if streams is not None else ["East"],
        class_year="2026",
    )
    db.session.add(school_class)
    db.session.flush()
    return school_class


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


def _student(db, branch, school_class, admission, name, stream="East", admitted=None):
    student = Student(
        branch_id=branch.id,
        class_id=school_class.id,
        stream=stream,
        admission_number=admission,
        fullname=name,
        date_of_admission=admitted or date(2020, 1, 6),
        enrollment_status="active",
    )
    db.session.add(student)
    db.session.flush()
    return student


def _monday(on_date=None):
    on_date = on_date or date.today()
    return on_date - timedelta(days=on_date.weekday())


def _status(branch, code):
    return RollCallStatus.query.filter_by(branch_id=branch.id, code=code).one()


def test_setup_runs_once_and_starts_with_weekday_mornings(app, db):
    branch = _branch(db)
    db.session.commit()

    assert ensure_setup(branch.id) is True
    assert ensure_setup(branch.id) is False
    db.session.commit()

    session = RollCallSession.query.filter_by(branch_id=branch.id).one()
    assert session.name == "Morning"
    assert session.weekdays == [0, 1, 2, 3, 4]
    assert session.grade_forms is None
    codes = {
        row.code: row
        for row in RollCallStatus.query.filter_by(branch_id=branch.id).all()
    }
    assert codes["P"].is_default is True
    assert codes["P"].counts_as_present is True
    assert codes["A"].counts_as_present is False
    assert codes["S"].requires_note is False


def test_sessions_follow_the_weekday_and_the_classes_a_school_picks(app, db):
    branch = _branch(db)
    form_one = _class(db, branch, "Form 1", ["East"])
    _class(db, branch, "Grade 2", ["A"])
    db.session.commit()
    ensure_setup(branch.id)
    save_session(
        branch.id,
        {
            "name": "After lunch",
            "weekdays": ["0", "1", "2", "3", "4"],
            "grade_scope": "selected",
            "grades": ["Form 1"],
            "is_active": True,
        },
    )
    db.session.commit()

    monday = _monday()
    sunday = monday + timedelta(days=6)
    form_names = [row.name for row in sessions_for(branch.id, monday, form_one.grade_form)]
    grade_names = [row.name for row in sessions_for(branch.id, monday, "Grade 2")]
    sunday_names = [row.name for row in sessions_for(branch.id, sunday, "Form 1")]

    assert form_names == ["Morning", "After lunch"]
    assert grade_names == ["Morning"]
    assert sunday_names == []


def test_saving_writes_an_explicit_status_for_every_learner(app, db):
    branch = _branch(db)
    school_class = _class(db, branch)
    teacher = _teacher(db, branch, "0711000001", "Amina Teacher", is_admin=True)
    asha = _student(db, branch, school_class, 10, "Asha Njeri")
    ben = _student(db, branch, school_class, 11, "Ben Otieno")
    db.session.commit()
    ensure_setup(branch.id)
    db.session.commit()
    session = RollCallSession.query.filter_by(branch_id=branch.id).one()
    absent = _status(branch, "A")
    monday = _monday()

    with pytest.raises(RollCallError, match="must be marked"):
        save_marks(
            teacher,
            branch.id,
            school_class.id,
            "East",
            session.id,
            monday,
            {asha.id: {"status_id": absent.id, "note": "Home"}},
        )
    assert RollCallRegister.query.count() == 0

    present = _status(branch, "P")
    message = save_marks(
        teacher,
        branch.id,
        school_class.id,
        "East",
        session.id,
        monday,
        {
            asha.id: {"status_id": absent.id, "note": "Home"},
            ben.id: {"status_id": present.id},
        },
    )
    db.session.commit()

    assert "1 of 2" in message
    marks = {
        mark.student_id: mark
        for mark in RollCallMark.query.join(RollCallRegister).all()
    }
    assert marks[asha.id].status_name == "Absent"
    assert marks[asha.id].counts_as_present is False
    assert marks[asha.id].note == "Home"
    assert marks[ben.id].status_name == "Present"
    assert marks[ben.id].counts_as_present is True
    assert RollCallRegister.query.one().session_name == "Morning"

    save_session(
        branch.id,
        {
            "name": "Before break",
            "weekdays": ["0", "1", "2", "3", "4"],
            "grade_scope": "all",
            "grades": [],
            "is_active": True,
        },
        session_id=session.id,
    )
    db.session.commit()
    assert RollCallRegister.query.one().session_name == "Morning"
    assert session.name == "Before break"


def test_a_learner_who_joins_later_is_left_off_that_day(app, db):
    branch = _branch(db)
    school_class = _class(db, branch, streams=[])
    today = date.today()
    _student(
        db,
        branch,
        school_class,
        4,
        "Future Learner",
        stream=None,
        admitted=today + timedelta(days=1),
    )
    stayed = _student(
        db,
        branch,
        school_class,
        5,
        "Stayed Learner",
        stream=None,
        admitted=today,
    )
    db.session.commit()

    rows = learners_for(branch.id, school_class.id, "", today)
    assert [row.id for row in rows] == [stayed.id]


def test_class_teacher_cannot_mark_another_stream_or_a_locked_register(app, db):
    branch = _branch(db)
    school_class = _class(db, branch, streams=["East", "West"])
    owner = _teacher(db, branch, "0711000002", "East Teacher")
    other = _teacher(db, branch, "0711000003", "West Teacher")
    admin = _teacher(db, branch, "0711000004", "School Admin", is_admin=True)
    _student(db, branch, school_class, 20, "East Learner", stream="East")
    db.session.add(
        ClassTeacher(
            branch_id=branch.id,
            class_id=school_class.id,
            stream="East",
            teacher_id=owner.id,
        )
    )
    db.session.commit()
    ensure_setup(branch.id)
    db.session.commit()
    session = RollCallSession.query.filter_by(branch_id=branch.id).one()
    monday = _monday()

    assert can_mark(owner, branch.id, school_class.id, "East") is True
    assert can_mark(owner, branch.id, school_class.id, "West") is False
    with pytest.raises(RollCallError, match="not assigned"):
        save_marks(other, branch.id, school_class.id, "East", session.id, monday, {})

    save_marks(
        owner, branch.id, school_class.id, "East", session.id, monday, {}, mode="present"
    )
    set_locked(admin, branch.id, school_class.id, "East", session.id, monday, True)
    db.session.commit()
    with pytest.raises(RollCallError, match="locked"):
        save_marks(owner, branch.id, school_class.id, "East", session.id, monday, {})
    save_marks(admin, branch.id, school_class.id, "East", session.id, monday, {}, mode="present")
    db.session.commit()
    assert RollCallMark.query.one().status_name == "Present"


def test_admin_can_assign_roll_call_to_another_teacher(app, db, client):
    branch = _branch(db, "Marker School", "MS010")
    other_school = _branch(db, "Other School", "OS011")
    school_class = _class(db, branch, streams=["East", "West"])
    owner = _teacher(db, branch, "0711000101", "East Teacher")
    relief = _teacher(db, branch, "0711000102", "Relief Teacher")
    outsider = _teacher(db, other_school, "0711000104", "Outside Teacher")
    admin = _teacher(db, branch, "0711000103", "School Admin", is_admin=True)
    _student(db, branch, school_class, 21, "East Learner", stream="East")
    db.session.add(
        ClassTeacher(
            branch_id=branch.id,
            class_id=school_class.id,
            stream="East",
            teacher_id=owner.id,
        )
    )
    db.session.commit()
    ensure_setup(branch.id)
    db.session.commit()
    session = RollCallSession.query.filter_by(branch_id=branch.id).one()
    monday = _monday()
    slot = f"{school_class.id}::East"

    assert can_mark(relief, branch.id, school_class.id, "East") is False
    with pytest.raises(RollCallError, match="class teacher"):
        assign_marker(branch.id, school_class.id, "East", owner.id)

    with client.session_transaction() as sess:
        sess["_user_id"] = str(admin.id)
        sess["_fresh"] = True

    page = client.get("/admin/roll-call/settings")
    assert page.status_code == 200
    assert "Who can mark" in page.get_data(as_text=True)

    refused = client.post(
        "/admin/roll-call/settings",
        data={
            "branch_id": branch.id,
            "action": "assign_marker",
            "slot": slot,
            "teacher_id": outsider.id,
        },
        follow_redirects=True,
    )
    assert "this school" in refused.get_data(as_text=True)

    assigned = client.post(
        "/admin/roll-call/settings",
        data={
            "branch_id": branch.id,
            "action": "assign_marker",
            "slot": slot,
            "teacher_id": relief.id,
        },
        follow_redirects=True,
    )
    text = assigned.get_data(as_text=True)
    assert "can now mark" in text
    assert "Relief Teacher" in text

    db.session.expire_all()
    relief = db.session.get(Teacher, relief.id)
    assert can_mark(relief, branch.id, school_class.id, "East") is True
    assert can_mark(relief, branch.id, school_class.id, "West") is False
    assert [item["label"] for item in slots_for_user(relief, branch.id)] == ["Form 1 East"]
    assert can_mark(owner, branch.id, school_class.id, "East") is True

    save_marks(
        relief, branch.id, school_class.id, "East", session.id, monday, {}, mode="present"
    )
    db.session.commit()
    assert RollCallMark.query.one().status_name == "Present"

    with client.session_transaction() as sess:
        sess["_user_id"] = str(relief.id)
        sess["_fresh"] = True
    mark = client.get(f"/admin/roll-call?date={monday.isoformat()}")
    nav = mark.get_data(as_text=True).split('class="nav flex-column', 1)[1].split("</ul>", 1)[0]
    assert "Roll Call" in nav
    assert "My class" not in nav

    marker = RollCallMarker.query.filter_by(teacher_id=relief.id).one()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(admin.id)
        sess["_fresh"] = True
    removed = client.post(
        "/admin/roll-call/settings",
        data={
            "branch_id": branch.id,
            "action": "remove_marker",
            "marker_id": marker.id,
        },
        follow_redirects=True,
    )
    assert "was removed" in removed.get_data(as_text=True)
    db.session.expire_all()
    relief = db.session.get(Teacher, relief.id)
    assert can_mark(relief, branch.id, school_class.id, "East") is False
    assert can_mark(owner, branch.id, school_class.id, "East") is True


def test_sick_can_be_saved_without_a_note_and_a_used_session_is_turned_off(app, db):
    branch = _branch(db)
    school_class = _class(db, branch)
    teacher = _teacher(db, branch, "0711000005", "Admin Teacher", is_admin=True)
    student = _student(db, branch, school_class, 30, "Cate Wanjiku")
    db.session.commit()
    ensure_setup(branch.id)
    db.session.commit()
    session = RollCallSession.query.filter_by(branch_id=branch.id).one()
    sick = _status(branch, "S")
    monday = _monday()

    save_marks(
        teacher,
        branch.id,
        school_class.id,
        "East",
        session.id,
        monday,
        {student.id: {"status_id": sick.id, "note": ""}},
    )
    db.session.commit()
    assert RollCallMark.query.one().note is None
    with pytest.raises(RollCallError, match="Turn it off"):
        delete_session(branch.id, session.id)

    save_session(
        branch.id,
        {
            "name": "Morning",
            "weekdays": ["0", "1", "2", "3", "4"],
            "grade_scope": "all",
            "grades": [],
            "is_active": False,
        },
        session_id=session.id,
    )
    db.session.commit()
    assert sessions_for(branch.id, monday, "Form 1") == []
    assert RollCallRegister.query.one().session_name == "Morning"


def test_today_lists_absentees_and_registers_not_opened(app, db):
    branch = _branch(db)
    east = _class(db, branch, "Form 1", ["East"])
    west = _class(db, branch, "Form 2", ["West"])
    teacher = _teacher(db, branch, "0711000006", "Admin Teacher", is_admin=True)
    missing = _student(db, branch, east, 40, "Dina Kamau", stream="East")
    _student(db, branch, west, 41, "Eli Mwangi", stream="West")
    db.session.commit()
    ensure_setup(branch.id)
    db.session.commit()
    session = RollCallSession.query.filter_by(branch_id=branch.id).one()
    absent = _status(branch, "A")
    monday = _monday()
    save_marks(
        teacher,
        branch.id,
        east.id,
        "East",
        session.id,
        monday,
        {missing.id: {"status_id": absent.id, "note": ""}},
    )
    db.session.commit()

    board = today_board(branch.id, monday)
    assert board["opened"] == 1
    assert board["expected"] == 2
    assert board["absentees"][0]["fullname"] == "Dina Kamau"
    assert board["absentees"][0]["status_name"] == "Absent"
    assert board["unmarked"][0]["class_label"] == "Form 2 West"
    assert board["unmarked"][0]["session_name"] == "Morning"
    form_1 = next(row for row in board["summary"]["grades"] if row["grade"] == "Form 1")
    form_2 = next(row for row in board["summary"]["grades"] if row["grade"] == "Form 2")
    assert form_1["counts"]["Absent"] == 1
    assert form_1["counts"]["Sick"] == 0
    assert form_1["counts"]["Permitted"] == 0
    assert form_2["counts"]["Absent"] == 0
    assert board["summary"]["school"]["Absent"] == 1
    assert board["summary"]["school"]["Sick"] == 0
    assert board["groups"][0]["rows"][0]["fullname"] == "Dina Kamau"


def test_a_learner_is_listed_once_when_several_sessions_are_missed(app, db, client):
    branch = _branch(db, "Merge School", "MS011")
    school_class = _class(db, branch, "Form 1", ["East"])
    teacher = _teacher(db, branch, "0711000021", "Merge Teacher", is_admin=True)
    student = _student(db, branch, school_class, 81, "Lina Omar", stream="East")
    db.session.commit()
    ensure_setup(branch.id)
    afternoon = RollCallSession(
        branch_id=branch.id,
        name="Afternoon",
        sort_order=2,
        weekdays=[0, 1, 2, 3, 4],
        grade_forms=None,
        is_active=True,
    )
    db.session.add(afternoon)
    db.session.commit()
    morning = RollCallSession.query.filter_by(branch_id=branch.id, name="Morning").one()
    absent = _status(branch, "A")
    sick = _status(branch, "S")
    monday = _monday()
    save_marks(
        teacher,
        branch.id,
        school_class.id,
        "East",
        morning.id,
        monday,
        {student.id: {"status_id": absent.id, "note": "Away"}},
    )
    save_marks(
        teacher,
        branch.id,
        school_class.id,
        "East",
        afternoon.id,
        monday,
        {student.id: {"status_id": sick.id, "note": "Clinic"}},
    )
    db.session.commit()

    board = today_board(branch.id, monday)
    assert len(board["absentees"]) == 1
    row = board["absentees"][0]
    assert row["fullname"] == "Lina Omar"
    assert row["session_name"] == "Morning, Afternoon"
    assert row["status_name"] == "Absent, Sick"
    assert row["note"] == "Away, Clinic"
    assert len(board["groups"]) == 1
    assert len(board["groups"][0]["rows"]) == 1

    with client.session_transaction() as sess:
        sess["_user_id"] = str(teacher.id)
        sess["_fresh"] = True
    page = client.get(f"/admin/roll-call/today?date={monday.isoformat()}")
    text = page.get_data(as_text=True)
    assert page.status_code == 200
    assert text.count("LINA OMAR") == 1
    assert "Form 1 East" in text
    missed = text.split('class="table table-sm table-hover align-middle rc-missed', 1)[1]
    assert "<th>Class</th>" not in missed.split("</table>", 1)[0]
    assert "Morning, Afternoon" in text
    assert "rc-missed-acc" in text
    assert "Previous" in text


def test_mark_page_saves_from_the_class_teacher(app, db, client):
    branch = _branch(db)
    school_class = _class(db, branch)
    teacher = _teacher(db, branch, "0711000007", "Class Teacher")
    student = _student(db, branch, school_class, 50, "Farida Ali")
    db.session.add(
        ClassTeacher(
            branch_id=branch.id,
            class_id=school_class.id,
            stream="East",
            teacher_id=teacher.id,
        )
    )
    db.session.commit()

    with client.session_transaction() as sess:
        sess["_user_id"] = str(teacher.id)
        sess["_fresh"] = True

    monday = _monday()
    preview = client.get(f"/admin/roll-call?date={monday.isoformat()}")
    assert preview.status_code == 200
    page = preview.get_data(as_text=True)
    assert "Morning" in page
    assert "FARIDA ALI" in page
    assert "Not marked yet" in page
    assert "Rest Absent" in page
    assert "recorded at registration" in page

    session = RollCallSession.query.filter_by(branch_id=branch.id).one()
    absent = _status(branch, "A")
    saved = client.post(
        "/admin/roll-call",
        data={
            "action": "save",
            "branch_id": branch.id,
            "slot": f"{school_class.id}::East",
            "session_id": session.id,
            "date": monday.isoformat(),
            f"status_{student.id}": absent.id,
            f"note_{student.id}": "Away",
        },
        follow_redirects=True,
    )
    assert saved.status_code == 200
    assert "not present" in saved.get_data(as_text=True).lower()
    mark = RollCallMark.query.one()
    assert mark.status_name == "Absent"
    assert mark.note == "Away"

    sunday = monday + timedelta(days=6)
    if sunday <= date.today():
        closed = client.get(f"/admin/roll-call?date={sunday.isoformat()}")
        closed_page = closed.get_data(as_text=True)
        assert "No roll call on Sunday" in closed_page
        assert "Mon" in closed_page


def test_ajax_save_and_sheet_errors_stay_on_the_page(app, db, client):
    branch = _branch(db, "Ajax School", "AX010")
    school_class = _class(db, branch)
    teacher = _teacher(db, branch, "0711000019", "Ajax Teacher")
    student = _student(db, branch, school_class, 70, "Hodan Ali")
    db.session.add(
        ClassTeacher(
            branch_id=branch.id,
            class_id=school_class.id,
            stream="East",
            teacher_id=teacher.id,
        )
    )
    db.session.commit()

    with client.session_transaction() as sess:
        sess["_user_id"] = str(teacher.id)
        sess["_fresh"] = True

    monday = _monday()
    preview = client.get(f"/admin/roll-call?date={monday.isoformat()}")
    assert preview.status_code == 200
    session = RollCallSession.query.filter_by(branch_id=branch.id).one()
    absent = _status(branch, "A")
    saved = client.post(
        "/admin/roll-call",
        data={
            "action": "save",
            "branch_id": branch.id,
            "slot": f"{school_class.id}::East",
            "session_id": session.id,
            "date": monday.isoformat(),
            f"status_{student.id}": absent.id,
        },
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert saved.status_code == 200
    assert saved.is_json
    assert "Roll call saved" in saved.get_json()["message"]
    assert RollCallMark.query.one().status_name == "Absent"

    page = client.get(f"/admin/roll-call?date={monday.isoformat()}")
    text = page.get_data(as_text=True)
    assert 'id="uiBlocker"' in text
    assert "Saving roll call" in text
    assert "Generating day sheet" in text
    assert "Generating week sheet" in text

    failed = client.get(
        f"/admin/roll-call/pdf?date={monday.isoformat()}&slot=999::East",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert failed.status_code == 400
    assert failed.is_json
    assert failed.get_json()["error"]


def test_admin_can_open_settings_and_the_school_register(app, db, client):
    branch = _branch(db, "Admin School", "AS009")
    school_class = _class(db, branch)
    admin = _teacher(db, branch, "0711000008", "Head Teacher", is_admin=True)
    _student(db, branch, school_class, 60, "Gedi Hassan")
    db.session.commit()

    with client.session_transaction() as sess:
        sess["_user_id"] = str(admin.id)
        sess["_fresh"] = True

    settings = client.get("/admin/roll-call/settings")
    assert settings.status_code == 200
    text = settings.get_data(as_text=True)
    assert "Before break" in text
    assert "Morning" in text
    assert "Counts as present" in text
    nav = text.split('class="nav flex-column', 1)[1].split("</ul>", 1)[0]
    assert nav.find("Class Setup") < nav.find("Sms &amp; Notifications") < nav.find("Roll Call") < nav.find("Subjects")

    monday = _monday()
    today = client.get(f"/admin/roll-call/today?date={monday.isoformat()}")
    assert today.status_code == 200
    board = today.get_data(as_text=True)
    assert "Form 1" in board
    assert "Not marked" in board
    assert "to mark" in board
    assert "rc-unmarked-card" in board
    assert "Mark Form 1 East" not in board
    assert "Whole school" in board
    assert "rcTodayChart" in board
    assert "0 absent" in board


def test_view_reports_an_absence_from_an_earlier_session(app, db):
    branch = _branch(db, "Report School", "RS010")
    school_class = _class(db, branch)
    teacher = _teacher(db, branch, "0711000009", "Report Teacher", is_admin=True)
    student = _student(db, branch, school_class, 70, "Hana Yusuf")
    db.session.commit()
    ensure_setup(branch.id)
    save_session(
        branch.id,
        {
            "name": "After lunch",
            "weekdays": ["0", "1", "2", "3", "4"],
            "grade_scope": "all",
            "grades": [],
            "is_active": True,
        },
    )
    db.session.commit()

    monday = _monday()
    if monday >= date.today():
        monday = monday - timedelta(days=7)
    sessions = sessions_for(branch.id, monday, school_class.grade_form)
    morning = next(row for row in sessions if row.name == "Morning")
    later = next(row for row in sessions if row.name == "After lunch")
    absent = _status(branch, "A")
    save_marks(
        teacher,
        branch.id,
        school_class.id,
        "East",
        morning.id,
        monday,
        {student.id: {"status_id": absent.id, "note": "Home"}},
    )
    db.session.commit()

    same_day = learner_attendance(
        branch.id,
        school_class.id,
        "East",
        monday,
        sessions,
        [student.id],
        later.id,
    )[student.id]
    assert same_day["alert"] == "Today(morning): Absent"
    assert same_day["summary"][0]["name"] == "Absent"
    assert same_day["days"] == []

    tuesday = monday + timedelta(days=1)
    if tuesday <= date.today():
        tuesday_sessions = sessions_for(branch.id, tuesday, school_class.grade_form)
        next_day = learner_attendance(
            branch.id,
            school_class.id,
            "East",
            tuesday,
            tuesday_sessions,
            [student.id],
            morning.id,
        )[student.id]
        assert next_day["alert"] == "Yesterday(morning): Absent"
        assert next_day["days"]
        assert next_day["days"][0]["cells"][0]["status"] == "Absent"
        assert next_day["days"][0]["cells"][0]["note"] == "Home"

        save_marks(
            teacher,
            branch.id,
            school_class.id,
            "East",
            later.id,
            monday,
            {student.id: {"status_id": absent.id, "note": ""}},
        )
        db.session.commit()
        whole_day = learner_attendance(
            branch.id,
            school_class.id,
            "East",
            tuesday,
            tuesday_sessions,
            [student.id],
            morning.id,
        )[student.id]
        assert whole_day["alert"] == "Yesterday: Absent"

        save_marks(
            teacher,
            branch.id,
            school_class.id,
            "East",
            morning.id,
            tuesday,
            {student.id: {"status_id": absent.id, "note": ""}},
        )
        db.session.commit()
        later_today = next(row for row in tuesday_sessions if row.name == "After lunch")
        both = learner_attendance(
            branch.id,
            school_class.id,
            "East",
            tuesday,
            tuesday_sessions,
            [student.id],
            later_today.id,
        )[student.id]
        assert both["alert"] == "Yesterday: Absent, Today(morning): Absent"


def test_class_totals_count_a_session_and_the_day(app, db):
    branch = _branch(db, "Totals School", "TS011")
    school_class = _class(db, branch)
    teacher = _teacher(db, branch, "0711000010", "Totals Teacher", is_admin=True)
    away = _student(db, branch, school_class, 80, "Iman Noor")
    here = _student(db, branch, school_class, 81, "Juma Otieno")
    away.gender = "F"
    here.gender = "M"
    db.session.commit()
    ensure_setup(branch.id)
    save_session(
        branch.id,
        {
            "name": "After lunch",
            "weekdays": ["0", "1", "2", "3", "4"],
            "grade_scope": "all",
            "grades": [],
            "is_active": True,
        },
    )
    db.session.commit()

    monday = _monday()
    if monday >= date.today():
        monday = monday - timedelta(days=7)
    sessions = sessions_for(branch.id, monday, school_class.grade_form)
    morning = next(row for row in sessions if row.name == "Morning")
    later = next(row for row in sessions if row.name == "After lunch")
    absent = _status(branch, "A")
    sick = _status(branch, "S")
    present = _status(branch, "P")
    learners = [away.id, here.id]

    save_marks(
        teacher,
        branch.id,
        school_class.id,
        "East",
        morning.id,
        monday,
        {
            away.id: {"status_id": absent.id, "note": ""},
            here.id: {"status_id": present.id, "note": ""},
        },
    )
    db.session.commit()
    open_day = class_totals(
        branch.id, school_class.id, "East", monday, sessions, learners
    )
    morning_row = next(row for row in open_day["sessions"] if row["name"] == "Morning")
    later_row = next(row for row in open_day["sessions"] if row["name"] == "After lunch")
    absent_at = next(i for i, item in enumerate(open_day["extra"]) if item["name"] == "Absent")
    assert morning_row["present"] == 1
    assert morning_row["boys"] == 1
    assert morning_row["girls"] == 0
    assert morning_row["extra"][absent_at] == 1
    assert morning_row["unmarked"] == 0
    assert later_row["unmarked"] == 2
    assert [row["name"] for row in open_day["sessions"]] == ["Morning", "After lunch"]

    save_marks(
        teacher,
        branch.id,
        school_class.id,
        "East",
        later.id,
        monday,
        {
            away.id: {"status_id": sick.id, "note": ""},
            here.id: {"status_id": present.id, "note": ""},
        },
    )
    db.session.commit()
    closed = class_totals(
        branch.id, school_class.id, "East", monday, sessions, learners
    )
    closed_morning = next(row for row in closed["sessions"] if row["name"] == "Morning")
    closed_later = next(row for row in closed["sessions"] if row["name"] == "After lunch")
    sick_at = next(i for i, item in enumerate(closed["extra"]) if item["name"] == "Sick")
    assert closed_morning["present"] == 1
    assert closed_morning["boys"] == 1
    assert closed_later["present"] == 1
    assert closed_later["extra"][sick_at] == 1
    assert [row["name"] for row in closed["sessions"]] == ["Morning", "After lunch"]


def test_day_sheet_names_the_school_class_and_saved_marks(app, db):
    branch = _branch(db, "Hill School", "HS012")
    school_class = _class(db, branch)
    teacher = _teacher(db, branch, "0711000011", "Sheet Teacher", is_admin=True)
    student = _student(db, branch, school_class, 90, "Kito Wanjiku")
    db.session.commit()
    ensure_setup(branch.id)
    db.session.commit()
    monday = _monday()
    if monday >= date.today():
        monday = monday - timedelta(days=7)
    session = sessions_for(branch.id, monday, school_class.grade_form)[0]
    absent = _status(branch, "A")
    save_marks(
        teacher,
        branch.id,
        school_class.id,
        "East",
        session.id,
        monday,
        {student.id: {"status_id": absent.id, "note": "Home"}},
    )
    db.session.commit()

    sheet = day_sheet(branch, school_class.id, "East", monday)
    assert sheet["school"] == "Hill School"
    assert sheet["class_label"] == "Form 1 East"
    assert "Monday" in sheet["date_label"] or sheet["date_label"]
    assert sheet["sessions"] == ["Morning"]
    assert sheet["rows"][0]["fullname"] == "Kito Wanjiku"
    assert sheet["rows"][0]["cells"][0]["status"] == "Absent"
    assert sheet["rows"][0]["cells"][0]["glyph"] == "A"
    assert sheet["rows"][0]["cells"][0]["note"] == "Home"
    morning = sheet["analysis"]["rows"][0]
    entire = sheet["analysis"]["rows"][-1]
    absent_at = next(
        index for index, column in enumerate(sheet["analysis"]["columns"]) if column["name"] == "Absent"
    )
    assert morning["name"] == "Morning"
    assert morning["present"] == 0
    assert morning["extra"][absent_at] == 1
    assert morning["unmarked"] == 0
    assert entire["name"] == "Entire day"
    assert entire["present"] == 0
    assert entire["extra"][absent_at] == 1
    assert sheet["analysis"]["total"] == 1
    marks = {item["mark"]: item["name"] for item in sheet["legend"]}
    assert marks["✓"] == "Present"
    assert marks["A"] == "Absent"
    assert marks["L"] == "Late"
    assert marks["S"] == "Sick"
    assert marks["E"] == "Permitted"
    assert all(item["name"] != "Not marked" for item in sheet["legend"])
    with app.app_context():
        html = render_template("roll_call/sheet_pdf.html", **sheet)
    grid = html.find('<table class="grid"')
    assert html.find('class="key"') < grid < html.find('class="by foot"')
    assert "Home" in html
    assert 'class="watermark">HILL SCHOOL' in html
    assert "Shuleka Tech" in html
    assert "info@shuleka.com" in html
    assert "counter(page)" in html
    assert "counter(pages)" in html
    assert "Analysis" in html
    assert "Boys" in html
    assert "Entire day" in html
    assert "Present includes late" not in html
    assert sheet["marked_by"] == "Marked by Sheet Teacher"


def test_week_sheet_collects_the_marked_days(app, db):
    branch = _branch(db, "Hill School", "HS013")
    school_class = _class(db, branch)
    teacher = _teacher(db, branch, "0711000012", "Week Teacher", is_admin=True)
    student = _student(db, branch, school_class, 91, "Lela Njeri")
    db.session.commit()
    ensure_setup(branch.id)
    db.session.commit()
    monday = _monday()
    if monday >= date.today():
        monday = monday - timedelta(days=7)
    session = sessions_for(branch.id, monday, school_class.grade_form)[0]
    absent = _status(branch, "A")
    save_marks(
        teacher,
        branch.id,
        school_class.id,
        "East",
        session.id,
        monday,
        {student.id: {"status_id": absent.id, "note": ""}},
    )
    db.session.commit()

    pack = week_sheet(branch, school_class.id, "East", monday)
    assert pack["school"] == "Hill School"
    assert pack["class_label"] == "Form 1 East"
    assert "–" in pack["week_label"]
    monday_group = next(day for day in pack["day_groups"] if day["label"] == "Mon")
    monday_at = 0
    for day in pack["day_groups"]:
        if day["label"] == "Mon":
            break
        monday_at += len(day["sessions"])
    assert monday_group["label"] == "Mon"
    assert "Week Teacher" in pack["marked_by"]
    assert pack["rows"][0]["cells"][monday_at]["glyph"] == "A"
    assert all(
        cell["glyph"] == ""
        for index, cell in enumerate(pack["rows"][0]["cells"])
        if index != monday_at
    )
    assert any(item["mark"] == "✓" and item["name"] == "Present" for item in pack["legend"])
    assert pack["analysis"]["by"] == "day"
    absent_at = next(
        index for index, column in enumerate(pack["analysis"]["columns"]) if column["name"] == "Absent"
    )
    monday_row = next(row for row in pack["analysis"]["rows"] if row["name"] == "Mon")
    assert monday_row["present"] == 0
    assert monday_row["extra"][absent_at] == 1
    with app.app_context():
        html = render_template("roll_call/sheet_pdf.html", **pack)
    grid = html.find('<table class="grid week"')
    assert html.find('class="key"') < grid < html.find('class="by foot"')


def test_page_fit_stays_readable_across_a_seven_day_week():
    full = page_fit(51, 21)
    width = full["num_pct"] + full["adm_pct"] + full["name_pct"] + full["mark_pct"] * 21
    assert 99.5 <= width <= 100.5
    assert full["cell"] >= 10
    assert full["glyph"] >= 12
    assert full["caption"] >= 8
    assert full["session"] >= 8
    small = page_fit(5, 15)
    assert small["cell"] >= 12
    assert small["glyph"] >= 14


def test_learner_numbers_continue_on_the_next_page(app):
    pytest.importorskip("weasyprint")
    from io import BytesIO

    from pypdf import PdfReader
    from weasyprint import HTML

    rows = [
        {
            "admission_number": 1000 + number,
            "fullname": f"Learner {number}",
            "cells": [{"glyph": "✓", "note": "", "tone": "present"}],
        }
        for number in range(1, 46)
    ]
    fit = page_fit(len(rows), 1, extra_mm=8)
    context = {
        "school": "Hill School",
        "address": "P.O. Box 1",
        "email": "office@hill.test",
        "class_label": "Form 1 East",
        "date_label": "Monday, 01 Dec 2026",
        "marked_by": "Marked by Teacher",
        "sessions": ["Morning"],
        "rows": rows,
        "legend": [{"mark": "✓", "name": "Present"}],
        "analysis": {
            "by": "session",
            "columns": [],
            "rows": [{
                "name": "Morning",
                "day": False,
                "present": 45,
                "boys": 0,
                "girls": 0,
                "extra": [],
                "unmarked": 0,
            }],
        },
        "fit": fit,
    }
    with app.app_context():
        html = render_template("roll_call/sheet_pdf.html", **context)
    reader = PdfReader(BytesIO(HTML(string=html).write_pdf()))
    assert len(reader.pages) >= 2
    first = reader.pages[0].extract_text() or ""
    second = reader.pages[1].extract_text() or ""
    assert "1" in first
    assert "Page 1 of" in first
    assert "Page 2 of" in second
    assert "Learner 1" not in second
    later = [str(number) for number in range(20, 46) if str(number) in second]
    assert later


def test_student_attendance_counts_present_days_and_recent_weeks(app, db, client):
    branch = _branch(db, "Attendance School", "AT012")
    school_class = _class(db, branch, streams=["East"])
    teacher = _teacher(db, branch, "0711000201", "Attendance Admin", is_admin=True)
    learner = _student(db, branch, school_class, 31, "Asha Njeri", stream="East")
    other = _student(db, branch, school_class, 32, "Ben Otieno", stream="East")
    db.session.commit()
    ensure_setup(branch.id)
    db.session.commit()
    monday = _monday()
    if monday >= date.today():
        monday = monday - timedelta(days=7)
    session = sessions_for(branch.id, monday, school_class.grade_form)[0]
    absent = _status(branch, "A")
    late = _status(branch, "L")
    first = monday - timedelta(days=14)
    middle = monday - timedelta(days=7)

    save_marks(
        teacher, branch.id, school_class.id, "East", session.id, first,
        {
            learner.id: {"status_id": late.id},
            other.id: {"status_id": late.id},
        },
    )
    save_marks(
        teacher, branch.id, school_class.id, "East", session.id, middle, {}, mode="present"
    )
    save_marks(
        teacher, branch.id, school_class.id, "East", session.id, monday,
        {
            learner.id: {"status_id": absent.id, "note": "Home"},
            other.id: {"status_id": absent.id, "note": ""},
        },
    )
    db.session.commit()

    summary = student_attendance(learner.id)
    assert summary["marked_days"] == 3
    assert summary["present_days"] == 2
    assert summary["missed_days"] == 1
    assert summary["rate"] == 67
    assert summary["chart"] == "line"
    assert [week["rate"] for week in summary["weeks"]] == [100, 100, 0]
    assert summary["recent"][0]["outcome"] == "Missed"
    assert "Home" in summary["recent"][0]["detail"]
    assert summary["recent"][1]["outcome"] == "Present"
    assert student_attendance(other.id)["missed_days"] == 1
    stranger = _student(db, branch, school_class, 33, "No Register", stream="East")
    db.session.commit()
    assert student_attendance(stranger.id)["has_marks"] is False

    with client.session_transaction() as sess:
        sess["_user_id"] = str(teacher.id)
        sess["_fresh"] = True
    page = client.get(f"/admin/student_profile/{learner.id}")
    assert page.status_code == 200
    text = page.get_data(as_text=True)
    assert 'href="#attendance"' in text
    assert text.find('href="#student-info"') < text.find('href="#academics"') < text.find('href="#attendance"')
    assert "67%" in text
    assert "Attendance by week" in text
    assert "Home" in text
    assert "stuAttendanceChart" in text
