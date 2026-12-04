from types import SimpleNamespace

from flask import render_template

from .test_cbe_report_summary import _branch, _class, _sitting, _student
from ..bushra.modals.subjects_db import Subject
from ..bushra.modules.admin.services.grading_844 import previous_844_subject_marks


def _subject(db, name, code, category):
    subject = Subject(
        name=name,
        code=code,
        category=category,
        is_examinable=True,
        is_compulsory=True,
    )
    db.session.add(subject)
    db.session.flush()
    return subject


def test_previous_844_column_uses_the_exam_just_before_this_one(db):
    branch = _branch(db)
    form3 = _class(db, branch, "Form 3")
    form4 = _class(db, branch, "Form 4")
    grade6 = _class(db, branch, "Grade 6")
    student = _student(db, branch, form4)
    english = _subject(db, "844 English Previous", "844EN", "Languages")
    kiswahili = _subject(db, "844 Kiswahili Previous", "844KS", "Languages")

    _sitting(db, branch, form3, student, english, "End Term", 2025, "III", 60)
    _sitting(db, branch, grade6, student, english, "Opener", 2026, "I", 99)
    current = _sitting(db, branch, form4, student, english, "Mid Term", 2026, "I", 75)
    _sitting(db, branch, form4, student, english, "End Term", 2026, "II", 90)
    _sitting(db, branch, form4, student, kiswahili, "Mid Term", 2026, "I", 40)
    db.session.commit()

    prior = previous_844_subject_marks([student.id], current.id)

    assert prior[student.id]["name"] == "End Term"
    english_mark = prior[student.id]["subjects"][english.id]
    assert english_mark["marks"] == 60
    assert english_mark["percent"] == 60
    assert kiswahili.id not in prior[student.id]["subjects"]


def test_previous_844_column_stays_empty_without_an_earlier_exam(db):
    branch = _branch(db)
    form4 = _class(db, branch, "Form 4")
    student = _student(db, branch, form4)
    english = _subject(db, "844 English Only", "844EO", "Languages")
    current = _sitting(db, branch, form4, student, english, "Opener", 2026, "I", 70)
    db.session.commit()

    assert previous_844_subject_marks([student.id], current.id) == {}


def _card(previous_name, change):
    return {
        "school_logo": None,
        "branch_name": "AMAL SECONDARY",
        "passport_path": None,
        "name": "ABDISHAKUR MOHAMED HUSSEIN",
        "gender": "M",
        "admission_number": "673",
        "class": "Form 4",
        "stream": "East",
        "class_teacher": None,
        "previous_exam_name": previous_name,
        "exam": {"name": "End Term", "term": "I", "year": 2026},
        "exam_trend": [],
        "summary": {
            "final_grade": "B+",
            "total_points": 70,
            "mean_score": 67.8,
            "remarks": "Good effort.",
        },
        "subjects": [
            {
                "code": "101",
                "subject": "English",
                "marks": 74,
                "grade": "B+",
                "points": 10,
                "comment": "Very good.",
                "teacher_initials": "J.O",
                "previous_marks": 60,
                "previous_out_of": 100,
                "change": change,
            }
        ],
    }


def test_844_report_card_shows_previous_exam_only_when_one_exists(app):
    with_previous = render_template(
        "academics/report_card_844.html",
        data=[_card("End Term", "+14")],
        school=None,
        pdf_lite=True,
    )
    without_previous = render_template(
        "academics/report_card_844.html",
        data=[_card(None, None)],
        school=None,
        pdf_lite=True,
    )

    assert "End Term" in with_previous
    assert ">Change<" in with_previous or "Change</th>" in with_previous
    assert "+14" in with_previous
    assert "Change</th>" not in without_previous


def test_844_header_groups_contact_then_the_exam(app):
    school = SimpleNamespace(
        school_code="P.O. BOX 28-70100 GARISSA - KENYA",
        email="bushraschools2021@gmail.com",
        motto="Learn to change our land",
    )
    card = _card(None, None)
    card["branch_name"] = "BUSHRA HIGH SCHOOL"
    card["school_logo"] = "logo.jpg"
    html = render_template(
        "academics/report_card_844.html",
        data=[card],
        school=school,
        pdf_lite=True,
    )

    address_at = html.index("P.O. BOX 28-70100 GARISSA - KENYA")
    email_at = html.index("bushraschools2021@gmail.com")
    exam_at = html.index('class="rc-exam-block"')
    assert address_at < email_at < exam_at
    assert "Email:" not in html
    assert "rc-school-contact" in html
    assert 'class="rc-logo-frame"' in html
    assert 'class="rc-motto"' in html
    assert "LEARN TO CHANGE OUR LAND" in html
    assert html.index('class="rc-logo-frame"') < html.index('class="rc-motto"')
