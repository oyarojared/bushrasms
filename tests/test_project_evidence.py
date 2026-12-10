from io import BytesIO
from pathlib import Path

from PIL import Image
from werkzeug.datastructures import FileStorage

from ..bushra.modals.branches_db import Branch, BranchClasses
from ..bushra.modals.project_evidence_db import CbeProject, CbeProjectPhoto
from ..bushra.modals.staff_db import SuperAdminBranch, Teacher
from ..bushra.modals.students_db import Student
from ..bushra.modals.subjects_db import Lesson, Subject
from ..bushra.modules.admin.services.parents import sync_parent_for_student
from ..bushra.modules.admin.services.project_evidence import publish_evidence
from ..bushra.modules.admin.utils.teacher_utils import hash_staff_password


def _school(db, name="Valley Primary", code="CP001"):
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
        streams=["A"],
        class_year="2026",
    )
    db.session.add(school_class)
    db.session.flush()
    return branch, school_class


def _teacher(db, branch, phone, username, is_admin=False):
    teacher = Teacher(
        branch_id=branch.id,
        employer="BOM",
        fullname="Amina Hassan" if not is_admin else "School Admin",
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


def _subject(db, name, code):
    subject = Subject(
        name=name,
        code=code,
        category="Sciences",
        is_examinable=True,
    )
    db.session.add(subject)
    db.session.flush()
    return subject


def _learner(db, branch, school_class, name, admission, phone):
    student = Student(
        fullname=name,
        gender="Female",
        admission_number=admission,
        branch_id=branch.id,
        class_id=school_class.id,
        stream="A",
        parent_fullname="Parent",
        parent_phone=phone,
    )
    db.session.add(student)
    db.session.flush()
    sync_parent_for_student(student)
    return student


def _png(width, height, color):
    buffer = BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


def _login_staff(client, username):
    response = client.post(
        "/auth/login",
        data={"username": username, "password": "secret12"},
    )
    assert response.status_code == 302


def _publish_fields(school_class, subject, student_id="", whole_class=False):
    data = {
        "term": "I",
        "year": "2026",
        "competencies": "Collaboration and critical thinking",
        "comment": "The group worked carefully and explained the model.",
        "details": "Built a market stall from timber offcuts.",
        "subject_id": str(subject.id),
        "student_id": str(student_id or ""),
        "class_id": str(school_class.id),
        "stream": "A",
        "photos": (_png(1800, 900, "red"), "market.png"),
    }
    if whole_class:
        data["whole_class"] = "y"
    return data


def test_project_photo_folder_is_created_outside_the_app(app):
    root = Path(app.root_path).parent.parent.parent / "uploads" / "project_photos"
    assert root.is_dir()
    assert "bushrasms" not in root.parts


def test_teacher_publishes_for_one_learner_and_only_that_parent_can_open_it(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, school_class = _school(db)
    teacher = _teacher(db, branch, "0711000001", "amina1")
    subject = _subject(db, "Project Agriculture", "PAG1")
    learner = _learner(db, branch, school_class, "Asha Ali", 41, "0712345678")
    other = _learner(db, branch, school_class, "Baraka Noor", 42, "0799000111")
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

    _login_staff(client, "amina1")
    page = client.get("/admin/project-evidence", follow_redirects=True)
    html = page.get_data(as_text=True)
    assert "CBE Project Evidence" in html
    assert 'name="class_id"' in html
    assert 'name="stream"' in html
    assert "CBE Projects" in html
    assert "Grade 4 A ·" not in html
    assert "Add this project to the CBE learning portfolio" in html
    assert "Select grade to build a CBE Learning portfolio" in html
    assert "Select learners to publish this photo(s) for" in html
    assert "This picture(s) will appear on the parent portal" in html
    assert html.index("Project details") < html.index("Competencies Tested")
    assert html.index("Competencies Tested") < html.index("Teacher's comment")
    assert html.index("Learning area") < html.index("pe-submit")
    assert 'maxlength="100"' in html

    too_long = _publish_fields(school_class, subject, learner.id)
    too_long["details"] = "A" * 101
    blocked = client.post(
        f"/admin/project-evidence?class_id={school_class.id}&stream=A",
        data=too_long,
        follow_redirects=True,
    )
    assert b"100 characters" in blocked.data
    assert CbeProject.query.count() == 0

    long_competencies = _publish_fields(school_class, subject, learner.id)
    long_competencies["competencies"] = "B" * 101
    blocked_competencies = client.post(
        f"/admin/project-evidence?class_id={school_class.id}&stream=A",
        data=long_competencies,
        follow_redirects=True,
    )
    long_comment = _publish_fields(school_class, subject, learner.id)
    long_comment["comment"] = "C" * 101
    blocked_comment = client.post(
        f"/admin/project-evidence?class_id={school_class.id}&stream=A",
        data=long_comment,
        follow_redirects=True,
    )
    assert b"100 characters" in blocked_competencies.data
    assert b"100 characters" in blocked_comment.data
    assert CbeProject.query.count() == 0

    published = client.post(
        f"/admin/project-evidence?class_id={school_class.id}&stream=A",
        data=_publish_fields(school_class, subject, learner.id),
        follow_redirects=True,
    )
    assert b"Published for Asha Ali." in published.data
    photo = CbeProjectPhoto.query.one()
    assert len(photo.token) == 64
    display = tmp_path / photo.token[:2] / f"{photo.token}.jpg"
    thumb = tmp_path / photo.token[:2] / f"{photo.token}_thumb.jpg"
    assert display.is_file() and thumb.is_file()
    assert max(Image.open(display).size) <= 1600
    assert max(Image.open(thumb).size) <= 480

    predictable = client.get("/admin/project-evidence/photos/1")
    assert predictable.status_code == 404
    public = client.get(f"/uploads/project_photos/{photo.token[:2]}/{photo.token}.jpg")
    assert public.status_code == 404

    client.get("/auth/logout")
    locked = client.get(f"/auth/parent/project-photos/{photo.token}")
    assert locked.status_code == 302
    assert "parent-login" in locked.headers["Location"]

    parent = client.post(
        "/auth/parent-login",
        data={"phone": "0712345678", "pin": "5678"},
        follow_redirects=True,
    )
    assert b"CBE Learning Portfolio" in parent.data
    assert b"View more" not in parent.data
    assert b"Built a market stall from timber offcuts." in parent.data
    assert b"Collaboration and critical thinking" in parent.data
    assert b"worked carefully" in parent.data
    assert b"Subject Teacher: Amina Hassan" in parent.data
    opened = client.get(f"/auth/parent/project-photos/{photo.token}")
    assert opened.status_code == 200
    assert opened.mimetype == "image/jpeg"
    assert opened.data[:2] == b"\xff\xd8"
    thumb_response = client.get(f"/auth/parent/project-photos/{photo.token}?thumb=1")
    assert thumb_response.mimetype == "image/jpeg"
    assert "private" in thumb_response.headers["Cache-Control"]

    client.get("/auth/logout")
    client.post(
        "/auth/parent-login",
        data={"phone": "0799000111", "pin": "0111"},
    )
    hidden = client.get(f"/auth/parent/project-photos/{photo.token}")
    assert hidden.status_code == 404
    other_page = client.get(f"/auth/parent/children/{other.id}")
    assert b"Built a market stall" not in other_page.data


def test_one_class_photo_is_published_for_every_learner(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, school_class = _school(db, name="Hill Primary", code="CP002")
    teacher = _teacher(db, branch, "0711000002", "amina2")
    subject = _subject(db, "Project Creative Arts", "PCA2")
    first = _learner(db, branch, school_class, "Asha Ali", 51, "0712000001")
    second = _learner(db, branch, school_class, "Baraka Noor", 52, "0712000002")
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

    _login_staff(client, "amina2")
    published = client.post(
        f"/admin/project-evidence?class_id={school_class.id}&stream=A",
        data=_publish_fields(school_class, subject, whole_class=True),
        follow_redirects=True,
    )
    assert b"Published for every learner in Grade 4 A (2)." in published.data
    assert CbeProject.query.count() == 1
    assert CbeProjectPhoto.query.count() == 1
    token = CbeProjectPhoto.query.one().token
    stored = list(tmp_path.rglob(f"{token}*.jpg"))
    assert len(stored) == 2

    client.get("/auth/logout")
    for phone, pin, student in (
        ("0712000001", "0001", first),
        ("0712000002", "0002", second),
    ):
        page = client.post(
            "/auth/parent-login",
            data={"phone": phone, "pin": pin},
            follow_redirects=True,
        )
        assert b"Built a market stall from timber offcuts." in page.data
        assert token.encode() in page.data
        assert b"other learners in the class" in page.data
        opened = client.get(f"/auth/parent/project-photos/{token}")
        assert opened.status_code == 200
        client.get("/auth/logout")
        assert student.id


def test_published_list_shows_one_page_of_a_term(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, school_class = _school(db, name="Page Primary", code="CP007")
    teacher = _teacher(db, branch, "0711000007", "amina7")
    subject = _subject(db, "Project Agriculture", "PAG7")
    learner = _learner(db, branch, school_class, "Asha Ali", 71, "0717000001")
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
    for number in range(1, 10):
        publish_evidence(
            teacher,
            school_class.id,
            "A",
            subject.id,
            learner.id,
            False,
            "I",
            2026,
            f"Stall note {number:02d}",
            "Observation",
            "Kept at it.",
            [FileStorage(stream=_png(40, 30, "red"), filename=f"{number}.png")],
        )
    _login_staff(client, "amina7")
    page = client.get(
        f"/admin/project-evidence?class_id={school_class.id}&stream=A"
    )
    html = page.get_data(as_text=True)
    assert "Stall note 09" in html
    assert "Stall note 01" not in html
    assert "Older" in html
    oldest_shown = CbeProject.query.order_by(CbeProject.id.desc()).offset(7).first()
    older = client.get(
        f"/admin/project-evidence?class_id={school_class.id}&stream=A"
        f"&published_year=2026&published_term=I&before={oldest_shown.id}"
    )
    older_html = older.get_data(as_text=True)
    assert "Stall note 01" in older_html
    assert "Stall note 09" not in older_html


def test_a_large_class_lists_learners_and_can_narrow_them(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, school_class = _school(db, name="Crowd Primary", code="CP009")
    teacher = _teacher(db, branch, "0711000009", "amina9")
    subject = _subject(db, "Project Science", "PS9")
    for number in range(1, 22):
        _learner(
            db,
            branch,
            school_class,
            f"Learner {number:02d}",
            900 + number,
            f"0719{number:06d}",
        )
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
    _login_staff(client, "amina9")
    page = client.get(f"/admin/project-evidence?class_id={school_class.id}&stream=A")
    html = page.get_data(as_text=True)
    assert "Select learners to publish this photo(s) for" in html
    assert "This picture(s) will appear on the parent portal" in html
    assert 'id="learner-search"' in html
    assert html.count('name="student_ids"') == 21
    assert "Learner 01" in html
    assert "Learner 21" in html


def test_one_photo_can_be_published_for_chosen_learners(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, school_class = _school(db, name="Group Primary", code="CP008")
    teacher = _teacher(db, branch, "0711000008", "amina8")
    subject = _subject(db, "Project Science", "PS8")
    first = _learner(db, branch, school_class, "Asha Ali", 81, "0718000001")
    second = _learner(db, branch, school_class, "Baraka Noor", 82, "0718000002")
    third = _learner(db, branch, school_class, "Chumo Dee", 83, "0718000003")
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
    _login_staff(client, "amina8")
    data = _publish_fields(school_class, subject)
    data["student_id"] = ""
    data["student_ids"] = [str(first.id), str(second.id)]
    published = client.post(
        f"/admin/project-evidence?class_id={school_class.id}&stream=A",
        data=data,
        follow_redirects=True,
    )
    assert b"Published for Asha Ali and Baraka Noor." in published.data
    assert CbeProject.query.count() == 1
    assert CbeProjectPhoto.query.count() == 1
    token = CbeProjectPhoto.query.one().token

    client.get("/auth/logout")
    for phone, pin, student, visible in (
        ("0718000001", "0001", first, True),
        ("0718000002", "0002", second, True),
        ("0718000003", "0003", third, False),
    ):
        client.post(
            "/auth/parent-login",
            data={"phone": phone, "pin": pin},
            follow_redirects=True,
        )
        page = client.get(f"/auth/parent/children/{student.id}")
        if visible:
            assert b"Built a market stall from timber offcuts." in page.data
            assert token.encode() in page.data
            assert b"This picture may include other learners." in page.data
            assert b"in the class" not in page.data
        else:
            assert b"Built a market stall" not in page.data
            opened = client.get(f"/auth/parent/project-photos/{token}")
            assert opened.status_code == 404
        client.get("/auth/logout")


def test_parent_sees_three_photos_then_a_view_more_control(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, school_class = _school(db, name="Ridge Primary", code="CP006")
    teacher = _teacher(db, branch, "0711000006", "amina6")
    subject = _subject(db, "Project Science", "PS6")
    learner = _learner(db, branch, school_class, "Asha Ali", 61, "0716000001")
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
    uploads = [
        FileStorage(stream=_png(80, 60, color), filename=f"{color}.png")
        for color in ("red", "green", "blue", "yellow")
    ]
    publish_evidence(
        teacher,
        school_class.id,
        "A",
        subject.id,
        learner.id,
        False,
        "I",
        2026,
        "Four photos of the same stall.",
        "Observation",
        "Kept going until the stall stood.",
        uploads,
    )
    tokens = [photo.token.encode() for photo in CbeProjectPhoto.query.order_by(CbeProjectPhoto.id)]
    client.post(
        "/auth/parent-login",
        data={"phone": "0716000001", "pin": "0001"},
        follow_redirects=True,
    )
    page = client.get(f"/auth/parent/children/{learner.id}")
    html = page.data
    assert b"View more" in html
    split = html.index(b"View more")
    shown, folded = html[:split], html[split:]
    assert all(token in shown for token in tokens[:3])
    assert tokens[3] not in shown
    assert tokens[3] in folded


def test_a_teacher_cannot_publish_for_a_class_they_do_not_teach(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, school_class = _school(db, name="Lake Primary", code="CP003")
    other_class = BranchClasses(
        branch_id=branch.id,
        grade_form="Grade 5",
        streams=["A"],
        class_year="2026",
    )
    db.session.add(other_class)
    db.session.flush()
    teacher = _teacher(db, branch, "0711000003", "amina3")
    subject = _subject(db, "Project English", "PEN3")
    learner = _learner(db, branch, school_class, "Asha Ali", 61, "0713000001")
    db.session.add(
        Lesson(
            branch_id=branch.id,
            class_id=other_class.id,
            stream="A",
            subject_id=subject.id,
            teacher_id=teacher.id,
        )
    )
    db.session.commit()

    _login_staff(client, "amina3")
    refused = client.post(
        f"/admin/project-evidence?class_id={school_class.id}&stream=A",
        data=_publish_fields(school_class, subject, learner.id),
        follow_redirects=True,
    )
    assert b"not one you can publish" in refused.data
    assert CbeProject.query.count() == 0


def test_school_admin_can_publish_for_any_grade_in_the_school(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, grade4 = _school(db, name="Admin Primary", code="CP010")
    grade6 = BranchClasses(
        branch_id=branch.id,
        grade_form="Grade 6",
        streams=["A"],
        class_year="2026",
    )
    db.session.add(grade6)
    db.session.flush()
    admin = _teacher(db, branch, "0711000010", "admin10", is_admin=True)
    colleague = _teacher(db, branch, "0711000011", "amina10")
    subject = _subject(db, "Project Agriculture", "PAG10")
    learner = _learner(db, branch, grade6, "Asha Ali", 101, "0718100001")
    db.session.add(
        Lesson(
            branch_id=branch.id,
            class_id=grade6.id,
            stream="A",
            subject_id=subject.id,
            teacher_id=colleague.id,
        )
    )
    db.session.commit()
    assert admin.id and grade4.id
    _login_staff(client, "admin10")
    page = client.get("/admin/project-evidence")
    html = page.get_data(as_text=True)
    assert "Select grade to build a CBE Learning portfolio" in html
    assert "Grade 4" in html
    assert "Grade 6" in html
    published = client.post(
        f"/admin/project-evidence?class_id={grade6.id}&stream=A",
        data=_publish_fields(grade6, subject, learner.id),
        follow_redirects=True,
    )
    assert b"Published for Asha Ali." in published.data
    client.get("/auth/logout")
    parent = client.post(
        "/auth/parent-login",
        data={"phone": "0718100001", "pin": "0001"},
        follow_redirects=True,
    )
    assert b"Subject Teacher: Amina Hassan" in parent.data
    assert b"Subject Teacher: School Admin" not in parent.data


def test_super_admin_publishes_only_inside_assigned_schools(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    first, grade_one = _school(db, name="North Primary", code="CP011")
    second, grade_two = _school(db, name="South Primary", code="CP012")
    outside, outside_class = _school(db, name="West Primary", code="CP013")
    grade_two.grade_form = "Grade 8"
    outside_class.grade_form = "Grade 9"
    lead = Teacher(
        branch_id=first.id,
        employer="BOM",
        fullname="Super Lead",
        gender="F",
        title="Mrs",
        phone="0711000012",
        username="super12",
        password_hash=hash_staff_password("secret12"),
        is_super_admin=True,
    )
    db.session.add(lead)
    db.session.flush()
    db.session.add_all(
        [
            SuperAdminBranch(teacher_id=lead.id, branch_id=first.id),
            SuperAdminBranch(teacher_id=lead.id, branch_id=second.id),
        ]
    )
    subject = _subject(db, "Project Science", "PS12")
    learner = _learner(db, second, grade_two, "Baraka Noor", 121, "0718200001")
    teacher = _teacher(db, second, "0711000013", "amina12")
    db.session.add(
        Lesson(
            branch_id=second.id,
            class_id=grade_two.id,
            stream="A",
            subject_id=subject.id,
            teacher_id=teacher.id,
        )
    )
    db.session.commit()
    assert grade_one.id and outside.id
    _login_staff(client, "super12")
    waiting = client.get("/admin/project-evidence")
    assert b"Select a school" in waiting.data
    assert b"Grade 8" not in waiting.data
    chosen = client.get(
        f"/admin/project-evidence?branch={second.id}", follow_redirects=True
    )
    assert b"Grade 8" in chosen.data
    assert b"Grade 4" not in chosen.data
    published = client.post(
        f"/admin/project-evidence?branch={second.id}&class_id={grade_two.id}&stream=A",
        data=_publish_fields(grade_two, subject, learner.id),
        follow_redirects=True,
    )
    assert b"Published for Baraka Noor." in published.data
    blocked = client.post(
        f"/admin/project-evidence?class_id={outside_class.id}&stream=A",
        data=_publish_fields(outside_class, subject, learner.id),
        follow_redirects=True,
    )
    assert b"not one you can publish" in blocked.data


def test_system_admin_can_publish_in_any_school(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    first, grade_one = _school(db, name="East Primary", code="CP014")
    second, grade_two = _school(db, name="Lake Primary", code="CP015")
    grade_two.grade_form = "Grade 7"
    person = Teacher(
        branch_id=first.id,
        employer="BOM",
        fullname="System Lead",
        gender="M",
        title="Mr",
        phone="0711000014",
        username="system14",
        password_hash=hash_staff_password("secret12"),
        is_system_admin=True,
    )
    db.session.add(person)
    db.session.flush()
    subject = _subject(db, "Project Art", "PA14")
    learner = _learner(db, second, grade_two, "Zawadi Noor", 141, "0718400001")
    teacher = _teacher(db, second, "0711000015", "amina14")
    db.session.add(
        Lesson(
            branch_id=second.id,
            class_id=grade_two.id,
            stream="A",
            subject_id=subject.id,
            teacher_id=teacher.id,
        )
    )
    db.session.commit()
    assert grade_one.id
    _login_staff(client, "system14")
    page = client.get("/admin/project-evidence")
    html = page.get_data(as_text=True)
    assert "Select a school" in html
    assert "East Primary" in html
    assert "Lake Primary" in html
    assert "Grade 7" not in html
    chosen = client.get(
        f"/admin/project-evidence?branch={second.id}", follow_redirects=True
    )
    assert b"Grade 7" in chosen.data
    published = client.post(
        f"/admin/project-evidence?branch={second.id}&class_id={grade_two.id}&stream=A",
        data=_publish_fields(grade_two, subject, learner.id),
        follow_redirects=True,
    )
    assert b"Published for Zawadi Noor." in published.data


def test_form_4_is_not_a_cbe_project_class(app, db, client):
    branch, _grade4 = _school(db, name="Senior Side", code="CP004")
    form4 = BranchClasses(
        branch_id=branch.id,
        grade_form="Form 4",
        streams=["A"],
        class_year="2026",
    )
    db.session.add(form4)
    db.session.flush()
    teacher = _teacher(db, branch, "0711000004", "amina4")
    subject = _subject(db, "Project Biology", "PBI4")
    db.session.add(
        Lesson(
            branch_id=branch.id,
            class_id=form4.id,
            stream="A",
            subject_id=subject.id,
            teacher_id=teacher.id,
        )
    )
    db.session.commit()
    _login_staff(client, "amina4")
    page = client.get("/admin/project-evidence")
    assert b"No CBE class is assigned to you yet" in page.data


def test_student_profile_has_a_cbe_portfolio_tab(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, school_class = _school(db, name="Profile Primary", code="CP017")
    teacher = _teacher(db, branch, "0711000018", "amina18")
    admin = _teacher(db, branch, "0711000019", "admin18", is_admin=True)
    subject = _subject(db, "Project Art", "PA18")
    learner = _learner(db, branch, school_class, "Asha Ali", 181, "0718800001")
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
    assert admin.id
    publish_evidence(
        teacher,
        school_class.id,
        "A",
        subject.id,
        learner.id,
        False,
        "I",
        2026,
        "Painted a market scene.",
        "Colour mixing",
        "Careful brushwork.",
        [FileStorage(stream=_png(80, 60, "red"), filename="art.png")],
    )
    _login_staff(client, "admin18")
    page = client.get(f"/admin/student_profile/{learner.id}")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "CBE Portfolio" in html
    assert "Subject: Project Art" in html
    assert "Grade 4" in html
    assert "Painted a market scene." in html
    assert "Subject Teacher: Amina Hassan" in html
    assert "thumb=1" in html
    assert html.index("Attendance") < html.index("CBE Portfolio")


def test_review_shows_one_page_and_one_thumbnail(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, school_class = _school(db, name="Review Paging", code="CP016")
    teacher = _teacher(db, branch, "0711000016", "amina16")
    admin = _teacher(db, branch, "0711000017", "admin16", is_admin=True)
    subject = _subject(db, "Project Science", "PS16")
    learner = _learner(db, branch, school_class, "Asha Ali", 161, "0718600001")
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
    assert admin.id
    for number in range(1, 10):
        publish_evidence(
            teacher,
            school_class.id,
            "A",
            subject.id,
            learner.id,
            False,
            "I",
            2026,
            f"Review note {number:02d}",
            "Observation",
            "Kept at it.",
            [FileStorage(stream=_png(40, 30, "red"), filename=f"{number}.png")],
        )
    _login_staff(client, "admin16")
    page = client.get("/admin/project-evidence/review")
    html = page.get_data(as_text=True)
    assert html.count("thumb=1") == 8
    assert "Review note 09" in html
    assert "Review note 01" not in html
    assert "Older" in html
    oldest_shown = CbeProject.query.order_by(CbeProject.id.desc()).offset(7).first()
    older = client.get(
        f"/admin/project-evidence/review?branch={branch.id}&before={oldest_shown.id}"
    )
    older_html = older.get_data(as_text=True)
    assert older_html.count("thumb=1") == 1
    assert "Review note 01" in older_html
    assert "Review note 09" not in older_html


def test_admin_can_remove_an_inappropriate_photo(app, db, client, tmp_path):
    app.config["PROJECT_PHOTO_ROOT"] = str(tmp_path)
    branch, school_class = _school(db, name="Review Primary", code="CP005")
    teacher = _teacher(db, branch, "0711000005", "amina5")
    admin = _teacher(db, branch, "0711000006", "admin5", is_admin=True)
    subject = _subject(db, "Project Science", "PSC5")
    learner = _learner(db, branch, school_class, "Asha Ali", 71, "0714000001")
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

    uploads = [
        FileStorage(stream=_png(200, 120, "red"), filename="one.png"),
        FileStorage(stream=_png(200, 120, "blue"), filename="two.png"),
    ]
    publish_evidence(
        teacher,
        school_class.id,
        "A",
        subject.id,
        learner.id,
        False,
        "I",
        2026,
        "Tested two soil samples.",
        "Observation and recording",
        "Clear notes in the book.",
        uploads,
    )
    photos = CbeProjectPhoto.query.order_by(CbeProjectPhoto.id).all()
    assert len(photos) == 2
    removed_token = photos[0].token
    kept_token = photos[1].token

    _login_staff(client, "admin5")
    page = client.get("/admin/project-evidence", follow_redirects=True)
    assert page.status_code == 200
    assert b"CBE Project Evidence" in page.data
    review = client.get("/admin/project-evidence/review")
    review_html = review.get_data(as_text=True)
    assert "Tested two soil samples." in review_html
    assert "Remove photo" in review_html
    assert review_html.count("thumb=1") == 1
    assert f"{kept_token}?thumb=1" not in review_html
    client.post(
        f"/admin/project-evidence/photos/{photos[0].id}/remove",
        data={"next": "/admin/project-evidence/review"},
        follow_redirects=True,
    )
    assert CbeProjectPhoto.query.filter_by(token=removed_token).count() == 0
    assert not (tmp_path / removed_token[:2] / f"{removed_token}.jpg").exists()
    assert CbeProjectPhoto.query.filter_by(token=kept_token).count() == 1

    client.get("/auth/logout")
    client.post(
        "/auth/parent-login",
        data={"phone": "0714000001", "pin": "0001"},
    )
    gone = client.get(f"/auth/parent/project-photos/{removed_token}")
    assert gone.status_code == 404
    kept = client.get(f"/auth/parent/project-photos/{kept_token}")
    assert kept.status_code == 200
    assert admin.id
