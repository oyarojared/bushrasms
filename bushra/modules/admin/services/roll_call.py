"""Roll call for a school that chooses its own sessions.

Sessions and statuses belong to the branch. A register is created only
when someone saves it, and every learner on that register gets an
explicit status. Opening the page does not mark anyone. An unmarked day stays unmarked
until a teacher saves a status for every learner, or uses Mark all present.
"""

import re
from datetime import date, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from ....modals import db
from ....modals.branches_db import BranchClasses
from ....modals.students_db import Student
from ....modals.roll_call_db import (
    RollCallMark,
    RollCallMarker,
    RollCallRegister,
    RollCallSession,
    RollCallSetup,
    RollCallStatus,
)
from ....modals.staff_db import ClassTeacher, Teacher
from ..utils.branch_utils import user_can_access_branch
from ..utils.class_teacher import (
    list_class_teacher_assignments,
    normalize_class_stream,
)
from .grades import (
    filter_active_classes,
    format_grade_form,
    get_branch_grade_names,
    live_class_name,
    sort_grade_list,
)
from .promotion import live_students_query


class RollCallError(ValueError):
    """The roll call change cannot be saved."""


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MAX_SESSIONS = 8
MAX_STATUSES = 8
NOTE_LIMIT = 200

_BLANK_STREAMS = {"", "null", "none", "all"}

_DEFAULT_STATUSES = (
    {"name": "Present", "code": "P", "counts_as_present": True, "requires_note": False, "is_default": True},
    {"name": "Late", "code": "L", "counts_as_present": True, "requires_note": False, "is_default": False},
    {"name": "Absent", "code": "A", "counts_as_present": False, "requires_note": False, "is_default": False},
    {"name": "Sick", "code": "S", "counts_as_present": False, "requires_note": False, "is_default": False},
    {"name": "Permitted", "code": "E", "counts_as_present": False, "requires_note": False, "is_default": False},
)


def ensure_setup(branch_id):
    """Give a school one Morning session and the usual statuses, once."""
    if RollCallSetup.query.filter_by(branch_id=branch_id).first():
        return False

    db.session.add(RollCallSetup(branch_id=branch_id))
    db.session.add(
        RollCallSession(
            branch_id=branch_id,
            name="Morning",
            sort_order=1,
            weekdays=[0, 1, 2, 3, 4],
            grade_forms=None,
            is_active=True,
        )
    )
    for index, item in enumerate(_DEFAULT_STATUSES, start=1):
        db.session.add(
            RollCallStatus(
                branch_id=branch_id,
                sort_order=index,
                is_active=True,
                **item,
            )
        )
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        return False
    return True


def can_manage(user, branch_id):
    if not user or not user_can_access_branch(branch_id, user):
        return False
    return bool(
        getattr(user, "is_admin", False)
        or getattr(user, "is_super_admin", False)
        or getattr(user, "is_system_admin", False)
    )


def can_mark(user, branch_id, class_id, stream):
    if not user or not user_can_access_branch(branch_id, user):
        return False
    if can_manage(user, branch_id):
        return True
    target = normalize_class_stream(stream)
    if _class_teacher_covers(user, branch_id, class_id, target):
        return True
    return _marker_covers(user, branch_id, class_id, target)


def _class_teacher_covers(user, branch_id, class_id, target):
    for assignment in list_class_teacher_assignments(user):
        if int(assignment.branch_id) != int(branch_id):
            continue
        if int(assignment.class_id) != int(class_id):
            continue
        assigned = normalize_class_stream(assignment.stream)
        if assigned is None or assigned == target:
            return True
    return False


def _marker_covers(user, branch_id, class_id, target):
    for assignment in getattr(user, "roll_call_assignments", []) or []:
        if int(assignment.branch_id) != int(branch_id):
            continue
        if int(assignment.class_id) != int(class_id):
            continue
        if normalize_class_stream(assignment.stream) == target:
            return True
    return False


def weekday_list(session):
    days = []
    for item in session.weekdays or []:
        try:
            day = int(item)
        except (TypeError, ValueError):
            continue
        if 0 <= day <= 6:
            days.append(day)
    return sorted(set(days))


def grade_list(session):
    raw = session.grade_forms or []
    return [format_grade_form(item) for item in raw if str(item or "").strip()]


def weekday_summary(days):
    days = sorted(set(days))
    if not days:
        return "No days"
    if days == list(range(days[0], days[-1] + 1)) and len(days) > 2:
        return f"{WEEKDAYS[days[0]]}–{WEEKDAYS[days[-1]]}"
    return ", ".join(WEEKDAYS[day] for day in days)


def grade_summary(grades):
    if not grades:
        return "Every class"
    return ", ".join(grades)


def session_applies(session, on_date, grade_form):
    if not session.is_active:
        return False
    if on_date.weekday() not in weekday_list(session):
        return False
    grades = grade_list(session)
    if not grades:
        return True
    return format_grade_form(grade_form) in grades


def stream_names(school_class):
    raw = school_class.streams
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",")]
    names = []
    for item in raw:
        text = str(item or "").strip()
        if text.lower() not in _BLANK_STREAMS:
            names.append(text)
    return names


def slot_token(class_id, stream):
    return f"{int(class_id)}::{stream or ''}"


def parse_slot_token(token):
    text = str(token or "")
    if "::" not in text:
        raise RollCallError("Choose a class first.")
    class_text, stream = text.split("::", 1)
    try:
        class_id = int(class_text)
    except ValueError as exc:
        raise RollCallError("Choose a class first.") from exc
    return class_id, stream


def class_slots(branch_id):
    classes = filter_active_classes(
        BranchClasses.query.filter_by(branch_id=branch_id).all()
    )
    ranked = sort_grade_list(
        [(school_class.id, school_class.grade_form) for school_class in classes],
        dedupe=False,
    )
    by_id = {school_class.id: school_class for school_class in classes}
    slots = []
    for class_id, _name in ranked:
        school_class = by_id[class_id]
        grade = live_class_name(school_class.grade_form)
        names = stream_names(school_class)
        if not names:
            slots.append(_slot(school_class.id, "", grade))
        else:
            for name in names:
                slots.append(_slot(school_class.id, name, grade))
    return slots


def slots_for_user(user, branch_id):
    slots = class_slots(branch_id)
    if can_manage(user, branch_id):
        return slots
    chosen = []
    seen = set()
    for slot in slots:
        target = normalize_class_stream(slot["stream"])
        covered = _class_teacher_covers(user, branch_id, slot["class_id"], target)
        covered = covered or _marker_covers(user, branch_id, slot["class_id"], target)
        if covered and slot["token"] not in seen:
            chosen.append(slot)
            seen.add(slot["token"])
    return chosen


def sessions_for(branch_id, on_date, grade_form, extra_ids=None):
    extra_ids = {int(item) for item in (extra_ids or []) if item}
    rows = (
        RollCallSession.query.filter_by(branch_id=branch_id)
        .order_by(RollCallSession.sort_order.asc(), RollCallSession.id.asc())
        .all()
    )
    chosen = []
    for row in rows:
        if session_applies(row, on_date, grade_form) or row.id in extra_ids:
            chosen.append(row)
    return chosen


def schedule_lines(branch_id):
    rows = (
        RollCallSession.query.filter_by(branch_id=branch_id, is_active=True)
        .order_by(RollCallSession.sort_order.asc(), RollCallSession.id.asc())
        .all()
    )
    return [
        {
            "name": row.name,
            "days": weekday_summary(weekday_list(row)),
            "grades": grade_summary(grade_list(row)),
        }
        for row in rows
    ]


def recent_mark_date(branch_id, on_date):
    """The latest earlier day that still has an active session."""
    rows = RollCallSession.query.filter_by(branch_id=branch_id, is_active=True).all()
    if not rows:
        return None
    for offset in range(1, 15):
        candidate = on_date - timedelta(days=offset)
        weekday = candidate.weekday()
        if any(weekday in weekday_list(row) for row in rows):
            return candidate
    return None


def active_statuses(branch_id):
    return (
        RollCallStatus.query.filter_by(branch_id=branch_id, is_active=True)
        .order_by(RollCallStatus.sort_order.asc(), RollCallStatus.id.asc())
        .all()
    )


def default_status(branch_id):
    row = RollCallStatus.query.filter_by(
        branch_id=branch_id,
        is_default=True,
        is_active=True,
    ).first()
    if row:
        return row
    return (
        RollCallStatus.query.filter_by(branch_id=branch_id, is_active=True)
        .order_by(RollCallStatus.sort_order.asc(), RollCallStatus.id.asc())
        .first()
    )


def status_tone(status):
    name = (status.name or "").strip().lower()
    code = (status.code or "").strip().upper()
    if name == "late" or code == "L":
        return "late"
    if any(word in name for word in ("sick", "permit", "excus")):
        return "excused"
    if status.counts_as_present:
        return "present"
    return "absent"


def status_payload(status):
    return {
        "id": status.id,
        "name": status.name,
        "code": status.code,
        "counts_as_present": bool(status.counts_as_present),
        "requires_note": bool(status.requires_note),
        "is_default": bool(status.is_default),
        "is_active": bool(status.is_active),
        "tone": status_tone(status),
    }


def find_register(branch_id, class_id, stream, session_id, on_date):
    return RollCallRegister.query.filter_by(
        branch_id=branch_id,
        class_id=class_id,
        stream=stream or "",
        session_id=session_id,
        register_date=on_date,
    ).first()


def slot_session_states(branch_id, class_id, stream, on_date):
    """Saved or not, for every session of this class on this day."""
    rows = (
        RollCallRegister.query.options(joinedload(RollCallRegister.marks))
        .filter_by(
            branch_id=branch_id,
            class_id=class_id,
            stream=stream or "",
            register_date=on_date,
        )
        .all()
    )
    states = {}
    for row in rows:
        absent = sum(1 for mark in row.marks if not mark.counts_as_present)
        if row.locked:
            label = "Locked"
        elif absent:
            label = f"{absent} not present"
        else:
            label = "All present"
        states[row.session_id] = label
    return states


def class_totals(branch_id, class_id, stream, on_date, sessions, student_ids):
    """Present totals for each session this school marks, with boys and girls."""
    wanted = [int(student_id) for student_id in (student_ids or [])]
    statuses = list(active_statuses(branch_id))
    extra = [status for status in statuses if status_tone(status) != "present"]
    extra_names = [status.name for status in extra]
    genders = {}
    if wanted:
        learners = Student.query.filter(Student.id.in_(wanted)).all()
        genders = {learner.id: _gender_group(learner.gender) for learner in learners}
    registers = (
        RollCallRegister.query.options(joinedload(RollCallRegister.marks))
        .filter_by(
            branch_id=branch_id,
            class_id=class_id,
            stream=stream or "",
            register_date=on_date,
        )
        .all()
    )
    saved = {
        register.session_id: {mark.student_id: mark for mark in register.marks}
        for register in registers
    }
    rows = []
    for session in sessions:
        bucket = _empty_total(extra_names)
        marks = saved.get(session.id, {})
        for student_id in wanted:
            _count_mark(bucket, marks.get(student_id), genders.get(student_id, ""))
        rows.append(_pack_total(session.name, False, bucket, extra_names))
    return {
        "extra": [{"name": status.name, "tone": status_tone(status)} for status in extra],
        "sessions": rows,
    }


def _gender_group(value):
    text = (value or "").strip().lower()
    if text.startswith("m"):
        return "boys"
    if text.startswith("f"):
        return "girls"
    return ""


def _empty_total(extra_names):
    return {
        "present": 0,
        "boys": 0,
        "girls": 0,
        "extra": {name: 0 for name in extra_names},
        "unmarked": 0,
    }


def _count_mark(bucket, mark, gender):
    if mark is None:
        bucket["unmarked"] += 1
        return
    _count_named(bucket, mark.status_name or "", bool(mark.counts_as_present), gender)


def _count_named(bucket, name, counts_as_present, gender):
    if name == "Unmarked" or not name:
        bucket["unmarked"] += 1
        return
    if counts_as_present:
        bucket["present"] += 1
        if gender == "boys":
            bucket["boys"] += 1
        elif gender == "girls":
            bucket["girls"] += 1
    if name in bucket["extra"]:
        bucket["extra"][name] += 1


def _pack_total(name, day, bucket, extra_names):
    return {
        "name": name,
        "day": day,
        "present": bucket["present"],
        "boys": bucket["boys"],
        "girls": bucket["girls"],
        "extra": [bucket["extra"][item] for item in extra_names],
        "unmarked": bucket["unmarked"],
    }


def day_sheet(branch, class_id, stream, on_date):
    """The saved roll call for one class on one day, ready to print."""
    school_class = BranchClasses.query.filter_by(id=class_id, branch_id=branch.id).first()
    if school_class is None:
        raise RollCallError("That class is not on this school.")
    stream_key = _assert_stream(school_class, stream)
    sessions = sessions_for(branch.id, on_date, school_class.grade_form)
    registers = (
        RollCallRegister.query.options(
            joinedload(RollCallRegister.marks).joinedload(RollCallMark.student),
            joinedload(RollCallRegister.marks).joinedload(RollCallMark.status),
            joinedload(RollCallRegister.marker),
        )
        .filter_by(
            branch_id=branch.id,
            class_id=school_class.id,
            stream=stream_key,
            register_date=on_date,
        )
        .all()
    )
    saved = {
        register.session_id: {mark.student_id: mark for mark in register.marks}
        for register in registers
    }
    by_session = {register.session_id: register for register in registers}
    learners = {student.id: student for student in learners_for(
        branch.id, school_class.id, stream_key, on_date
    )}
    for register in registers:
        for mark in register.marks:
            if mark.student and mark.student.id not in learners:
                learners[mark.student.id] = mark.student
    ordered = sorted(
        learners.values(),
        key=lambda student: (
            student.admission_number or 0,
            (student.fullname or "").lower(),
        ),
    )
    rows = []
    for student in ordered:
        cells = []
        for session in sessions:
            mark = saved.get(session.id, {}).get(student.id)
            cells.append(_sheet_cell(mark))
        rows.append(
            {
                "admission_number": student.admission_number,
                "fullname": student.fullname,
                "cells": cells,
            }
        )
    grade = live_class_name(school_class.grade_form)
    analysis = _sheet_analysis(branch.id, sessions, ordered, saved)
    return {
        "school": branch.branch_name,
        "address": (branch.school_code or "").strip(),
        "email": (branch.email or "").strip(),
        "class_label": f"{grade} {stream_key}".strip(),
        "date_label": on_date.strftime("%A, %d %b %Y"),
        "marked_by": _marked_by_line(sessions, by_session),
        "sessions": [session.name for session in sessions],
        "rows": rows,
        "analysis": analysis,
        "fit": page_fit(len(rows), len(sessions), extra_mm=42),
        "legend": sheet_legend(branch.id, rows),
    }


def week_sheet(branch, class_id, stream, on_date):
    """One grid for the week: learners once, then each day's sessions."""
    monday = on_date - timedelta(days=on_date.weekday())
    saved_days = []
    for offset in range(7):
        day = monday + timedelta(days=offset)
        sheet = day_sheet(branch, class_id, stream, day)
        if sheet["sessions"]:
            saved_days.append((day, sheet))
    if not saved_days:
        raise RollCallError("No roll call is set for this week.")
    blank = {"status": "—", "note": "", "tone": "empty", "glyph": "", "caption": "", "start": False, "end": False}
    by_learner = {}
    order = []
    for _day, sheet in saved_days:
        for row in sheet["rows"]:
            key = (row["admission_number"], row["fullname"])
            if key not in by_learner:
                by_learner[key] = {}
                order.append(key)
            by_learner[key][sheet["date_label"]] = row["cells"]
    rows = []
    for key in order:
        cells = []
        for _day, sheet in saved_days:
            found = by_learner[key].get(sheet["date_label"])
            source = found if found is not None else [blank] * len(sheet["sessions"])
            cells.extend(_edged_marks(source))
        admission_number, fullname = key
        rows.append(
            {
                "admission_number": admission_number,
                "fullname": fullname,
                "cells": cells,
            }
        )
    day_groups = []
    for day, sheet in saved_days:
        day_groups.append(
            {
                "label": day.strftime("%a"),
                "sessions": sheet["sessions"],
                "marker": _marker_name(sheet["marked_by"]),
            }
        )
    last = saved_days[-1][0]
    first_sheet = saved_days[0][1]
    mark_columns = sum(len(day["sessions"]) for day in day_groups)
    analysis_rows = []
    for day, sheet in saved_days:
        summary = next(row for row in sheet["analysis"]["rows"] if row["day"])
        analysis_rows.append({**summary, "name": day.strftime("%a")})
    return {
        "school": first_sheet["school"],
        "address": first_sheet["address"],
        "email": first_sheet["email"],
        "class_label": first_sheet["class_label"],
        "week_label": f"{monday.strftime('%a %d %b')} – {last.strftime('%a %d %b %Y')}",
        "marked_by": _week_marked_by(day_groups),
        "day_groups": day_groups,
        "rows": rows,
        "analysis": {
            "columns": first_sheet["analysis"]["columns"],
            "rows": analysis_rows,
            "by": "day",
        },
        "fit": page_fit(len(rows), mark_columns, extra_mm=36),
        "legend": sheet_legend(branch.id, rows),
    }


def page_fit(row_count, mark_columns, extra_mm=0):
    """Filing sizes for an A4 landscape register, through a 7-day week.

    Type stays large enough to read on paper. A long class continues on the
    next page instead of being reduced below that size.
    """
    content_w = 285.0
    header_mm = 30.0 + extra_mm
    thead_mm = 16.0
    content_h = 198.0
    rows = max(int(row_count or 0), 1)
    marks = max(int(mark_columns or 0), 1)
    spare = max(content_h - header_mm - thead_mm, 40)
    room = spare / rows
    num, adm, name = 8.0, 18.0, 62.0
    mark = (content_w - num - adm - name) / marks
    if mark < 12:
        name, adm = 50.0, 16.0
        mark = (content_w - num - adm - name) / marks
    if mark < 9:
        name, adm = 42.0, 14.0
        mark = (content_w - num - adm - name) / marks
    if room >= 9:
        cell, glyph, caption, session, day = 12, 14, 9, 10, 12
        title, contact, doc, by, pad = 18, 10, 12, 10, 1.1
    elif room >= 6.5:
        cell, glyph, caption, session, day = 11, 13, 8.5, 9, 11
        title, contact, doc, by, pad = 17, 10, 11, 10, 0.8
    else:
        cell, glyph, caption, session, day = 10, 12, 8, 8, 10
        title, contact, doc, by, pad = 16, 9, 11, 9, 0.45
    if mark < 14:
        session = min(session, 9)
    widths = [num, adm, name] + [mark] * marks
    share = 100.0 / sum(widths)
    return {
        "margin": "6mm",
        "row": round(min(12.0, max(5.0, room)), 2),
        "cell": cell,
        "glyph": glyph,
        "caption": caption,
        "session": session,
        "day": day,
        "title": title,
        "contact": contact,
        "doc": doc,
        "by": by,
        "pad": pad,
        "num_pct": round(num * share, 3),
        "adm_pct": round(adm * share, 3),
        "name_pct": round(name * share, 3),
        "mark_pct": round(mark * share, 3),
        "chrome": header_mm + thead_mm,
    }


def _sheet_analysis(branch_id, sessions, students, saved):
    """Session rows plus one entire-day row for the sheet footer."""
    statuses = list(active_statuses(branch_id))
    extra = [status for status in statuses if status_tone(status) != "present"]
    extra_names = [status.name for status in extra]
    rows = []
    for session in sessions:
        bucket = _empty_total(extra_names)
        marks = saved.get(session.id, {})
        for student in students:
            _count_mark(bucket, marks.get(student.id), _gender_group(student.gender))
        rows.append(_pack_total(session.name, False, bucket, extra_names))

    day = _empty_total(extra_names)
    for student in students:
        marks = [saved.get(session.id, {}).get(student.id) for session in sessions]
        gender = _gender_group(student.gender)
        if not sessions or any(mark is None for mark in marks):
            day["unmarked"] += 1
        if marks and all(mark is not None and mark.counts_as_present for mark in marks):
            day["present"] += 1
            if gender == "boys":
                day["boys"] += 1
            elif gender == "girls":
                day["girls"] += 1
        seen = set()
        for mark in marks:
            if mark is None:
                continue
            name = (mark.status_name or "").strip()
            if name in day["extra"] and name not in seen:
                day["extra"][name] += 1
                seen.add(name)
    rows.append(_pack_total("Entire day", True, day, extra_names))
    return {
        "columns": [{"name": status.name, "tone": status_tone(status)} for status in extra],
        "rows": rows,
        "total": len(students),
        "by": "session",
    }


def _sheet_cell(mark):
    if mark is None:
        cell = {"status": "Not marked", "note": "", "tone": "empty", "code": ""}
    else:
        code = ""
        if mark.status is not None and mark.status.code:
            code = mark.status.code.strip().upper()
        cell = {
            "status": mark.status_name,
            "note": mark.note or "",
            "tone": _mark_tone(mark),
            "code": code,
        }
    glyph, caption = _print_glyph(cell)
    cell["glyph"] = glyph
    cell["caption"] = caption
    return cell


def sheet_legend(branch_id, rows=None):
    """Tick for Present, then each other status code used by this school."""
    used = {}
    for row in rows or []:
        for cell in row.get("cells") or []:
            code = (cell.get("code") or "").strip().upper()
            name = (cell.get("status") or "").strip()
            if code and name.lower() not in ("", "not marked", "—", "-"):
                used[code] = name
    statuses = (
        RollCallStatus.query.filter_by(branch_id=branch_id)
        .order_by(RollCallStatus.sort_order.asc(), RollCallStatus.id.asc())
        .all()
    )
    items = [{"mark": "✓", "name": "Present"}]
    listed = set()
    for status in statuses:
        code = (status.code or "").strip().upper()
        name = (status.name or "").strip()
        if not status.is_active and code not in used:
            continue
        if name.lower() == "present":
            items[0]["name"] = name
            listed.add(code)
            continue
        if not code:
            continue
        items.append({"mark": code, "name": name})
        listed.add(code)
    for code, name in used.items():
        if code not in listed and name.lower() != "present":
            items.append({"mark": code, "name": name})
    return items


def _print_glyph(cell):
    status = (cell.get("status") or "").strip()
    lowered = status.lower()
    if lowered in ("", "not marked", "—", "-"):
        return "", ""
    if lowered == "present":
        return "✓", ""
    code = (cell.get("code") or "").strip().upper()
    if code:
        return code, ""
    return (status[:1] or "—").upper(), ""


def _edged_marks(cells):
    edged = []
    last = len(cells) - 1
    for index, cell in enumerate(cells):
        glyph, caption = _print_glyph(cell)
        edged.append(
            {
                **cell,
                "glyph": glyph,
                "caption": caption,
                "start": index == 0,
                "end": index == last,
            }
        )
    return edged


def _marker_name(line):
    text = (line or "").strip()
    if text.lower().startswith("marked by "):
        return text[10:].strip()
    if text == "Not marked yet":
        return ""
    return text


def _week_marked_by(day_groups):
    groups = {}
    order = []
    for day in day_groups:
        who = day.get("marker") or ""
        if not who:
            continue
        if who not in groups:
            groups[who] = []
            order.append(who)
        groups[who].append(day["label"])
    if not order:
        return "Not marked yet"
    if len(order) == 1:
        return f"Marked by {order[0]}"
    parts = [f"{who} ({', '.join(groups[who])})" for who in order]
    return "Marked by " + " · ".join(parts)


def _marked_by_line(sessions, by_session):
    named = []
    for session in sessions:
        register = by_session.get(session.id)
        who = ""
        if register and register.marker:
            who = (register.marker.fullname or "").strip()
        if who:
            named.append((session.name, who))
    if not named:
        return "Not marked yet"
    people = {who for _name, who in named}
    if len(people) == 1:
        return f"Marked by {named[0][1]}"
    return "Marked by " + ", ".join(f"{name} {who}" for name, who in named)


_REPORT_DAYS = 7
_ATTENDANCE_WEEKS = 12
_TONE_COLOR = {
    "present": "#34d399",
    "late": "#fbbf24",
    "excused": "#93c5fd",
    "absent": "#fb7185",
    "empty": "#e5e7eb",
}


def learner_attendance(
    branch_id, class_id, stream, on_date, sessions, student_ids, selected_session_id=None
):
    """Attendance for this date and the 7 days before it."""
    wanted = set(student_ids or [])
    since = on_date - timedelta(days=_REPORT_DAYS)
    yesterday = on_date - timedelta(days=1)
    school_class = BranchClasses.query.filter_by(id=class_id, branch_id=branch_id).first()
    yesterday_sessions = sessions_for(
        branch_id,
        yesterday,
        school_class.grade_form if school_class else "",
    )
    registers = (
        RollCallRegister.query.options(
            joinedload(RollCallRegister.marks),
            joinedload(RollCallRegister.session),
        )
        .filter(
            RollCallRegister.branch_id == branch_id,
            RollCallRegister.class_id == class_id,
            RollCallRegister.stream == (stream or ""),
            RollCallRegister.register_date >= since,
            RollCallRegister.register_date <= on_date,
        )
        .all()
    )
    saved = {}
    for register in registers:
        order = register.session.sort_order if register.session else 0
        for mark in register.marks:
            if wanted and mark.student_id not in wanted:
                continue
            saved.setdefault(mark.student_id, {})[
                (register.register_date, register.session_id)
            ] = (register, mark, order)

    result = {}
    for student_id in wanted:
        marks = saved.get(student_id, {})
        today = []
        for session in sessions:
            pair = marks.get((on_date, session.id))
            if pair is None:
                today.append(
                    {"name": session.name, "status": "Not marked", "note": "", "tone": "empty"}
                )
                continue
            _register, mark, _order = pair
            today.append(
                {
                    "name": session.name,
                    "status": mark.status_name,
                    "note": mark.note or "",
                    "tone": _mark_tone(mark),
                }
            )
        summary = {}
        earlier_today = []
        by_date = {}
        columns = {}
        for (mark_date, session_id), (register, mark, order) in marks.items():
            summary[mark.status_name] = summary.get(mark.status_name, 0) + 1
            if mark_date == on_date:
                if not mark.counts_as_present and session_id != selected_session_id:
                    earlier_today.append(
                        {
                            "order": order,
                            "session": register.session_name,
                            "status": mark.status_name,
                        }
                    )
                continue
            columns[session_id] = (order, register.session_name)
            by_date.setdefault(mark_date, {})[session_id] = {
                "status": mark.status_name,
                "note": mark.note or "",
                "tone": _mark_tone(mark),
            }
        earlier_today.sort(key=lambda item: item["order"])
        column_list = sorted(columns.items(), key=lambda item: (item[1][0], item[1][1].lower()))
        days = []
        blank = {"status": "—", "note": "", "tone": "empty"}
        for mark_date in sorted(by_date, reverse=True):
            cells = [
                by_date[mark_date].get(session_id, blank)
                for session_id, _meta in column_list
            ]
            days.append({"label": mark_date.strftime("%a %d %b"), "cells": cells})
        result[student_id] = {
            "today": today,
            "summary": [
                {"name": name, "count": count}
                for name, count in sorted(summary.items(), key=lambda item: (-item[1], item[0].lower()))
            ],
            "columns": [name for _session_id, (_order, name) in column_list],
            "days": days,
            "alert": _brief_alert(earlier_today, yesterday_sessions, marks, yesterday),
        }
    return result


def _session_phrase(day, session, status):
    session_name = (session or "").strip().lower()
    status_name = (status or "").strip()
    if not status_name:
        return ""
    if session_name:
        return f"{day}({session_name}): {status_name}"
    return f"{day}: {status_name}"


def _brief_alert(today_items, yesterday_sessions, marks, yesterday):
    """Short line for yesterday and for other sessions on this date."""
    day_bits = []
    statuses = []
    whole_day = bool(yesterday_sessions)
    for session in yesterday_sessions:
        pair = marks.get((yesterday, session.id))
        if pair is None:
            whole_day = False
            continue
        _register, mark, _order = pair
        if mark.counts_as_present:
            whole_day = False
            continue
        statuses.append((mark.status_name or "").strip())
        day_bits.append(_session_phrase("Yesterday", session.name, mark.status_name))
    today_bits = [
        _session_phrase("Today", item["session"], item["status"]) for item in today_items
    ]
    same_status = {name.lower() for name in statuses if name}
    if whole_day and len(yesterday_sessions) > 1 and len(same_status) == 1:
        parts = [_session_phrase("Yesterday", "", statuses[0])]
    else:
        parts = list(day_bits)
    parts.extend(today_bits)
    return ", ".join(part for part in parts if part)


def student_attendance(student_id):
    """Saved roll call for one learner, counted by day and by recent week."""
    marks = (
        RollCallMark.query.options(
            joinedload(RollCallMark.register).joinedload(RollCallRegister.session)
        )
        .filter(RollCallMark.student_id == student_id)
        .all()
    )
    empty = {
        "has_marks": False,
        "marked_days": 0,
        "present_days": 0,
        "missed_days": 0,
        "rate": 0,
        "statuses": [],
        "weeks": [],
        "recent": [],
        "chart": "status",
    }
    if not marks:
        return empty

    by_date = {}
    status_counts = {}
    for mark in marks:
        register = mark.register
        if register is None:
            continue
        day = by_date.setdefault(register.register_date, {"bits": []})
        name = (mark.status_name or "").strip() or "Marked"
        session_name = (register.session_name or "").strip()
        order = register.session.sort_order if register.session else 0
        day["bits"].append(
            {
                "order": order,
                "status": name,
                "session": session_name,
                "note": (mark.note or "").strip(),
                "present": bool(mark.counts_as_present),
            }
        )
        bucket = status_counts.setdefault(
            name, {"count": 0, "tone": _mark_tone(mark)}
        )
        bucket["count"] += 1

    for day in by_date.values():
        day["bits"].sort(key=lambda bit: (bit["order"], bit["session"].lower()))
        day["present"] = all(bit["present"] for bit in day["bits"])

    marked_days = len(by_date)
    present_days = sum(1 for day in by_date.values() if day["present"])
    missed_days = marked_days - present_days
    weeks = {}
    for mark_date, day in by_date.items():
        monday = mark_date - timedelta(days=mark_date.weekday())
        bucket = weeks.setdefault(monday, {"present": 0, "missed": 0})
        if day["present"]:
            bucket["present"] += 1
        else:
            bucket["missed"] += 1
    week_rows = []
    for monday in sorted(weeks)[-_ATTENDANCE_WEEKS:]:
        bucket = weeks[monday]
        total = bucket["present"] + bucket["missed"]
        week_rows.append(
            {
                "label": _short_date(monday),
                "present": bucket["present"],
                "missed": bucket["missed"],
                "rate": round(100 * bucket["present"] / total) if total else 0,
            }
        )
    recent = []
    for mark_date in sorted(by_date, reverse=True)[:10]:
        day = by_date[mark_date]
        recent.append(
            {
                "label": mark_date.strftime("%a") + " " + _short_date(mark_date),
                "outcome": "Present" if day["present"] else "Missed",
                "tone": "present" if day["present"] else "missed",
                "detail": _day_detail(day["bits"], day["present"]),
            }
        )
    statuses = [
        {
            "name": name,
            "count": bucket["count"],
            "tone": bucket["tone"],
            "color": _TONE_COLOR.get(bucket["tone"], _TONE_COLOR["absent"]),
        }
        for name, bucket in sorted(
            status_counts.items(), key=lambda item: (-item[1]["count"], item[0].lower())
        )
    ]
    return {
        "has_marks": True,
        "marked_days": marked_days,
        "present_days": present_days,
        "missed_days": missed_days,
        "rate": round(100 * present_days / marked_days) if marked_days else 0,
        "statuses": statuses,
        "weeks": week_rows,
        "recent": recent,
        "chart": "line" if len(week_rows) >= 2 else "status",
    }


def _short_date(on_date):
    return on_date.strftime("%d %b").lstrip("0")


def _day_detail(bits, present):
    labels = []
    for bit in bits:
        if present and bit["status"].lower() == "present" and not bit["note"]:
            continue
        if not present and bit["present"] and not bit["note"]:
            continue
        label = bit["status"]
        if bit["session"]:
            label = f"{label} · {bit['session']}"
        if bit["note"]:
            label = f"{label} ({bit['note']})"
        if label not in labels:
            labels.append(label)
    if labels:
        return ", ".join(labels)
    return "Present" if present else "Missed"


def _mark_tone(mark):
    name = (mark.status_name or "").strip().lower()
    if name == "late":
        return "late"
    if any(word in name for word in ("sick", "permit", "excus")):
        return "excused"
    if mark.counts_as_present:
        return "present"
    return "absent"


def load_register(branch_id, class_id, stream, session_id, on_date):
    return (
        RollCallRegister.query.options(
            joinedload(RollCallRegister.marks).joinedload(RollCallMark.student),
            joinedload(RollCallRegister.marks).joinedload(RollCallMark.status),
            joinedload(RollCallRegister.marker),
            joinedload(RollCallRegister.session),
            joinedload(RollCallRegister.school_class),
        )
        .filter_by(
            branch_id=branch_id,
            class_id=class_id,
            stream=stream or "",
            session_id=session_id,
            register_date=on_date,
        )
        .first()
    )


def learners_for(branch_id, class_id, stream, on_date, register=None):
    stream_filter = normalize_class_stream(stream)
    students = live_students_query(branch_id, class_id, stream=stream_filter).all()
    by_id = {}
    for student in students:
        admitted = student.date_of_admission
        if admitted and admitted > on_date:
            continue
        by_id[student.id] = student
    if register:
        for mark in register.marks:
            student = mark.student
            if student and student.id not in by_id:
                by_id[student.id] = student
    return sorted(
        by_id.values(),
        key=lambda student: (
            student.admission_number or 0,
            (student.fullname or "").lower(),
        ),
    )


def mark_sheet(branch_id, class_id, stream, session_id, on_date):
    """Rows for the marking page. Nothing is written."""
    register = load_register(branch_id, class_id, stream, session_id, on_date)
    students = learners_for(branch_id, class_id, stream, on_date, register)
    statuses = list(active_statuses(branch_id))
    seen = {row.id for row in statuses}
    if register:
        for mark in register.marks:
            if mark.status and mark.status_id not in seen:
                statuses.append(mark.status)
                seen.add(mark.status_id)
    fallback = default_status(branch_id)
    saved = {}
    if register:
        saved = {mark.student_id: mark for mark in register.marks}
    payload = [status_payload(status) for status in statuses]
    by_status = {item["id"]: item for item in payload}
    rows = []
    for student in students:
        mark = saved.get(student.id)
        status_id = mark.status_id if mark else None
        chosen = by_status.get(status_id)
        rows.append(
            {
                "id": student.id,
                "admission_number": student.admission_number,
                "fullname": student.fullname,
                "status_id": status_id,
                "status_name": chosen["name"] if chosen else (mark.status_name if mark else ""),
                "tone": chosen["tone"] if chosen else "empty",
                "note": (mark.note or "") if mark else "",
            }
        )
    return {
        "register": register,
        "rows": rows,
        "statuses": payload,
        "default_status": status_payload(fallback) if fallback else None,
    }


def save_marks(user, branch_id, class_id, stream, session_id, on_date, posted, mode="save"):
    school_class, session, stream_key = _checked_slot(
        user, branch_id, class_id, stream, session_id, on_date
    )
    fallback = default_status(branch_id)
    if mode == "present" and fallback is None:
        raise RollCallError("Add a default status in Roll call settings before marking.")

    register = load_register(branch_id, class_id, stream_key, session.id, on_date)
    if register and register.locked and not can_manage(user, branch_id):
        raise RollCallError("This roll call is locked.")
    if not session_applies(session, on_date, school_class.grade_form) and register is None:
        raise RollCallError("This class does not mark that session on this day.")

    catalog = {
        row.id: row
        for row in RollCallStatus.query.filter_by(branch_id=branch_id).all()
    }
    students = learners_for(branch_id, class_id, stream_key, on_date, register)
    existing = {}
    if register:
        existing = {mark.student_id: mark for mark in register.marks}

    planned = []
    for student in students:
        status, note = _planned_status(
            student,
            existing.get(student.id),
            posted,
            catalog,
            fallback,
            mode,
        )
        if status is None:
            raise RollCallError(
                "Every learner must be marked before this roll call can be saved."
            )
        planned.append((student, status, note))

    if register is None:
        register = RollCallRegister(
            branch_id=branch_id,
            class_id=school_class.id,
            stream=stream_key,
            session_id=session.id,
            session_name=session.name,
            class_name=live_class_name(school_class.grade_form),
            register_date=on_date,
            locked=False,
            marked_by_id=user.id,
        )
        db.session.add(register)
        db.session.flush()
    else:
        register.marked_by_id = user.id
        register.updated_at = datetime.now()

    out_count = 0
    for student, status, note in planned:
        mark = existing.get(student.id)
        if mark is None:
            mark = RollCallMark(register_id=register.id, student_id=student.id)
            db.session.add(mark)
        mark.status_id = status.id
        mark.status_name = status.name
        mark.counts_as_present = bool(status.counts_as_present)
        mark.note = note or None
        mark.marked_by_id = user.id
        mark.updated_at = datetime.now()
        if not status.counts_as_present:
            out_count += 1

    try:
        db.session.flush()
    except IntegrityError as exc:
        db.session.rollback()
        raise RollCallError("This roll call was just saved. Open it again.") from exc

    total = len(planned)
    if mode == "present":
        return "Everyone is marked present."
    if out_count == 0:
        return f"Roll call saved. All {total} learners are present."
    return f"Roll call saved. {out_count} of {total} are not present."


def set_locked(user, branch_id, class_id, stream, session_id, on_date, locked):
    if not can_manage(user, branch_id):
        raise RollCallError("Only a school admin can lock or unlock a roll call.")
    _class_id, stream_key = _stream_for_class(branch_id, class_id, stream)
    register = find_register(branch_id, _class_id, stream_key, session_id, on_date)
    if register is None:
        raise RollCallError("Save the roll call before locking it.")
    register.locked = bool(locked)
    register.updated_at = datetime.now()
    return "Roll call unlocked." if not locked else "Roll call locked."


def today_board(branch_id, on_date):
    registers = (
        RollCallRegister.query.options(
            joinedload(RollCallRegister.marks).joinedload(RollCallMark.student),
            joinedload(RollCallRegister.marker),
            joinedload(RollCallRegister.session),
            joinedload(RollCallRegister.school_class),
        )
        .filter_by(branch_id=branch_id, register_date=on_date)
        .all()
    )
    by_key = {
        (row.class_id, row.stream or "", row.session_id): row for row in registers
    }
    unmarked = []
    marked = []
    seen = set()
    for slot in class_slots(branch_id):
        for session in sessions_for(branch_id, on_date, slot["grade_form"]):
            key = (slot["class_id"], slot["stream"], session.id)
            register = by_key.get(key)
            if register is None:
                unmarked.append(
                    {
                        "class_id": slot["class_id"],
                        "stream": slot["stream"],
                        "session_id": session.id,
                        "grade": slot["grade_form"],
                        "class_label": slot["label"],
                        "session_name": session.name,
                    }
                )
                continue
            marked.append(_marked_row(register, slot["label"], session.name))
            seen.add(register.id)

    for register in registers:
        if register.id in seen:
            continue
        marked.append(
            _marked_row(
                register,
                _register_class_label(register),
                _register_session_name(register),
            )
        )

    absentees = []
    for register in registers:
        class_label = _register_class_label(register)
        session_name = _register_session_name(register)
        session_order = register.session.sort_order if register.session else 0
        for mark in register.marks:
            if mark.counts_as_present:
                continue
            student = mark.student
            status_name = mark.status_name or "Not present"
            absentees.append(
                {
                    "student_id": mark.student_id,
                    "fullname": student.fullname if student else "Learner",
                    "admission_number": student.admission_number if student else "",
                    "grade": _register_grade(register),
                    "class_label": class_label,
                    "session_name": session_name,
                    "status_name": status_name,
                    "tone": _out_tone(status_name),
                    "note": mark.note or "",
                    "class_id": register.class_id,
                    "stream": register.stream or "",
                    "session_id": register.session_id,
                    "_order": (
                        class_label.lower(),
                        session_order,
                        (student.fullname if student else "").lower(),
                    ),
                }
            )
    summary = _today_summary(branch_id, registers, unmarked + marked)
    grade_index = {row["grade"]: index for index, row in enumerate(summary["grades"])}
    absentees.sort(
        key=lambda item: (
            grade_index.get(item["grade"], 999),
            item["_order"],
        )
    )
    absentees = _one_learner_rows(absentees)
    marked.sort(key=lambda item: (item["class_label"].lower(), item["session_name"].lower()))
    unmarked.sort(key=lambda item: (item["class_label"].lower(), item["session_name"].lower()))

    expected = len(unmarked) + len(seen)
    return {
        "unmarked": unmarked,
        "marked": marked,
        "absentees": absentees,
        "groups": _group_by_grade(absentees, summary["grades"]),
        "waiting": _group_by_grade(unmarked, summary["grades"]),
        "saved": _group_by_grade(marked, summary["grades"]),
        "summary": summary,
        "expected": expected,
        "opened": len(seen),
    }


def _out_tone(name):
    key = (name or "").strip().lower()
    if "sick" in key:
        return "sick"
    if "permit" in key or "excus" in key:
        return "permitted"
    if "absent" in key:
        return "absent"
    return "other"


def _summary_color(tone):
    return {
        "absent": "#e11d48",
        "sick": "#d97706",
        "permitted": "#4b5563",
    }.get(tone, "#6366f1")


def _register_grade(register):
    if register.school_class:
        grade = live_class_name(register.school_class.grade_form)
    else:
        grade = register.class_name
    return grade or "Class"


def _today_summary(branch_id, registers, rows):
    statuses = (
        RollCallStatus.query.filter_by(branch_id=branch_id, is_active=True)
        .order_by(RollCallStatus.sort_order.asc(), RollCallStatus.id.asc())
        .all()
    )
    columns = []
    seen_names = set()
    for status in statuses:
        if status.counts_as_present:
            continue
        name = status.name
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        tone = _out_tone(name)
        columns.append({"name": name, "tone": tone, "color": _summary_color(tone)})

    by_grade = {}
    school = {}
    for register in registers:
        grade = _register_grade(register)
        for mark in register.marks:
            if mark.counts_as_present:
                continue
            name = mark.status_name or "Not present"
            if name not in seen_names:
                seen_names.add(name)
                tone = _out_tone(name)
                columns.append({"name": name, "tone": tone, "color": _summary_color(tone)})
            student_key = mark.student_id or id(mark)
            by_grade.setdefault(grade, {}).setdefault(name, set()).add(student_key)
            school.setdefault(name, set()).add(student_key)

    grade_order = []
    for row in rows:
        grade = row.get("grade") or "Class"
        if grade not in grade_order:
            grade_order.append(grade)
    for grade in by_grade:
        if grade not in grade_order:
            grade_order.append(grade)

    grades = []
    for grade in grade_order:
        counts = {
            column["name"]: len(by_grade.get(grade, {}).get(column["name"], ()))
            for column in columns
        }
        grades.append({"grade": grade, "counts": counts})
    return {
        "statuses": columns,
        "grades": grades,
        "school": {column["name"]: len(school.get(column["name"], ())) for column in columns},
    }


def _one_learner_rows(rows):
    """One row per learner, with every missed session on that row."""
    merged = []
    by_learner = {}
    for item in rows:
        key = item.get("student_id")
        if key is None:
            key = (
                item["class_id"],
                item["stream"],
                item["admission_number"],
                item["fullname"],
            )
        row = by_learner.get(key)
        if row is None:
            row = dict(item)
            row["sessions"] = []
            row["statuses"] = []
            row["notes"] = []
            by_learner[key] = row
            merged.append(row)
        if item["session_name"] not in row["sessions"]:
            row["sessions"].append(item["session_name"])
        status = {"name": item["status_name"], "tone": item["tone"]}
        if status not in row["statuses"]:
            row["statuses"].append(status)
        if item["note"] and item["note"] not in row["notes"]:
            row["notes"].append(item["note"])
    for row in merged:
        row["session_name"] = ", ".join(row["sessions"])
        row["status_name"] = ", ".join(status["name"] for status in row["statuses"])
        row["note"] = ", ".join(row["notes"])
        row["tone"] = row["statuses"][0]["tone"] if len(row["statuses"]) == 1 else "other"
        row.pop("_order", None)
    return merged


def _group_by_grade(rows, grades):
    index = {row["grade"]: position for position, row in enumerate(grades)}
    ordered = sorted(
        rows,
        key=lambda item: (
            index.get(item.get("grade"), 999),
            (item.get("class_label") or "").lower(),
            (item.get("session_name") or "").lower(),
            (item.get("fullname") or "").lower(),
        ),
    )
    groups = []
    current = None
    for row in ordered:
        grade = row.get("grade") or "Class"
        if current is None or current["grade"] != grade:
            current = {"grade": grade, "rows": []}
            groups.append(current)
        current["rows"].append(row)
    return groups


def settings_view(branch_id):
    names = get_branch_grade_names(branch_id)
    sessions = (
        RollCallSession.query.filter_by(branch_id=branch_id)
        .order_by(RollCallSession.sort_order.asc(), RollCallSession.id.asc())
        .all()
    )
    statuses = (
        RollCallStatus.query.filter_by(branch_id=branch_id)
        .order_by(RollCallStatus.sort_order.asc(), RollCallStatus.id.asc())
        .all()
    )
    last_session = len(sessions) - 1
    last_status = len(statuses) - 1
    return {
        "sessions": [
            _session_card(row, names, index, last_session)
            for index, row in enumerate(sessions)
        ],
        "statuses": [
            _status_card(row, index, last_status) for index, row in enumerate(statuses)
        ],
        "grade_names": names,
        "weekdays": [{"value": index, "label": label} for index, label in enumerate(WEEKDAYS)],
        "marker_slots": _marker_slots(branch_id),
        "school_teachers": _school_teachers(branch_id),
    }


def _school_teachers(branch_id):
    rows = (
        Teacher.query.filter_by(branch_id=branch_id)
        .order_by(Teacher.fullname.asc(), Teacher.id.asc())
        .all()
    )
    return [{"id": row.id, "name": row.fullname} for row in rows]


def _marker_slots(branch_id):
    rows = (
        RollCallMarker.query.options(joinedload(RollCallMarker.teacher))
        .filter_by(branch_id=branch_id)
        .all()
    )
    by_token = {}
    for row in rows:
        by_token.setdefault(slot_token(row.class_id, row.stream or ""), []).append(row)
    slots = []
    for slot in class_slots(branch_id):
        markers = by_token.get(slot["token"], [])
        markers.sort(
            key=lambda row: ((row.teacher.fullname if row.teacher else "") or "").lower()
        )
        slots.append(
            {
                "token": slot["token"],
                "label": slot["label"],
                "markers": [
                    {
                        "id": row.id,
                        "name": row.teacher.fullname if row.teacher else "Teacher",
                    }
                    for row in markers
                ],
            }
        )
    return slots


def assign_marker(branch_id, class_id, stream, teacher_id):
    class_id, stream_key = _stream_for_class(branch_id, class_id, stream)
    try:
        teacher_id = int(teacher_id)
    except (TypeError, ValueError) as exc:
        raise RollCallError("Choose a teacher from this school.") from exc
    teacher = Teacher.query.filter_by(id=teacher_id, branch_id=branch_id).first()
    if teacher is None:
        raise RollCallError("Choose a teacher from this school.")
    if _class_teacher_covers(teacher, branch_id, class_id, normalize_class_stream(stream_key)):
        raise RollCallError("This teacher already marks this class as its class teacher.")
    existing = RollCallMarker.query.filter_by(
        branch_id=branch_id,
        class_id=class_id,
        stream=stream_key,
        teacher_id=teacher.id,
    ).first()
    if existing:
        raise RollCallError("This teacher can already mark this class.")
    row = RollCallMarker(
        branch_id=branch_id,
        class_id=class_id,
        stream=stream_key,
        teacher_id=teacher.id,
    )
    db.session.add(row)
    db.session.flush()
    return row


def remove_marker(branch_id, marker_id):
    try:
        marker_id = int(marker_id)
    except (TypeError, ValueError) as exc:
        raise RollCallError("Choose an assignment first.") from exc
    row = RollCallMarker.query.filter_by(id=marker_id, branch_id=branch_id).first()
    if row is None:
        raise RollCallError("That assignment is not on this school.")
    db.session.delete(row)
    db.session.flush()


def save_session(branch_id, data, session_id=None):
    name = _clean_name(data.get("name"), "session", 40)
    weekdays = _clean_weekdays(data.get("weekdays"))
    grades = _clean_grades(branch_id, data.get("grade_scope"), data.get("grades"))
    is_active = bool(data.get("is_active", True))
    if _name_taken(RollCallSession, branch_id, name, session_id):
        raise RollCallError(f"This school already has a session named {name}.")

    if session_id is None:
        count = RollCallSession.query.filter_by(branch_id=branch_id).count()
        if count >= MAX_SESSIONS:
            raise RollCallError(f"A school can have up to {MAX_SESSIONS} sessions.")
        row = RollCallSession(
            branch_id=branch_id,
            name=name,
            sort_order=count + 1,
            weekdays=weekdays,
            grade_forms=grades,
            is_active=is_active,
        )
        db.session.add(row)
        return row

    row = _session_for_branch(branch_id, session_id)
    row.name = name
    row.weekdays = weekdays
    row.grade_forms = grades
    row.is_active = is_active
    row.updated_at = datetime.now()
    return row


def move_session(branch_id, session_id, direction):
    _move(RollCallSession, branch_id, session_id, direction)


def delete_session(branch_id, session_id):
    row = _session_for_branch(branch_id, session_id)
    used = RollCallRegister.query.filter_by(session_id=row.id).first()
    if used:
        raise RollCallError(
            "Teachers have already saved this session. Turn it off instead of removing it."
        )
    db.session.delete(row)
    db.session.flush()
    _pack_order(RollCallSession, branch_id)


def save_status(branch_id, data, status_id=None):
    name = _clean_name(data.get("name"), "status", 24)
    code = _clean_code(data.get("code"))
    counts_as_present = bool(data.get("counts_as_present"))
    requires_note = False
    make_default = bool(data.get("is_default"))
    is_active = bool(data.get("is_active", True))
    if _name_taken(RollCallStatus, branch_id, name, status_id):
        raise RollCallError(f"This school already has a status named {name}.")
    if _code_taken(branch_id, code, status_id):
        raise RollCallError(f"The code {code} is already used.")

    if status_id is None:
        count = RollCallStatus.query.filter_by(branch_id=branch_id).count()
        if count >= MAX_STATUSES:
            raise RollCallError(f"A school can have up to {MAX_STATUSES} statuses.")
        row = RollCallStatus(
            branch_id=branch_id,
            name=name,
            code=code,
            counts_as_present=counts_as_present,
            requires_note=requires_note,
            is_default=False,
            sort_order=count + 1,
            is_active=True,
        )
        db.session.add(row)
        db.session.flush()
        if make_default or default_status(branch_id) is None:
            _make_default(row)
        return row

    row = _status_for_branch(branch_id, status_id)
    if not is_active:
        _guard_deactivate(row)
    row.name = name
    row.code = code
    row.counts_as_present = counts_as_present
    row.requires_note = requires_note
    row.is_active = True if make_default else is_active
    row.updated_at = datetime.now()
    if make_default:
        _make_default(row)
    elif row.is_default and not row.is_active:
        raise RollCallError("Choose another default before turning this status off.")
    return row


def move_status(branch_id, status_id, direction):
    _move(RollCallStatus, branch_id, status_id, direction)


def delete_status(branch_id, status_id):
    row = _status_for_branch(branch_id, status_id)
    if row.is_default:
        raise RollCallError("Choose another default status before removing this one.")
    used = RollCallMark.query.filter_by(status_id=row.id).first()
    if used:
        raise RollCallError(
            "Teachers have used this status. Turn it off instead of removing it."
        )
    db.session.delete(row)
    db.session.flush()
    _pack_order(RollCallStatus, branch_id)


def assignment_for(user, assignment_id):
    if not assignment_id:
        return None
    return ClassTeacher.query.get(assignment_id)


def saved_label(register):
    if not register or not register.updated_at:
        return ""
    when = register.updated_at.strftime("%d %b %Y, %H:%M")
    who = register.marker.fullname if register.marker else ""
    if who:
        return f"{when} by {who}"
    return when


def _slot(class_id, stream, grade):
    stream = stream or ""
    label = f"{grade} {stream}".strip() or "Class"
    return {
        "class_id": class_id,
        "stream": stream,
        "grade_form": grade,
        "label": label,
        "token": slot_token(class_id, stream),
    }


def _checked_slot(user, branch_id, class_id, stream, session_id, on_date):
    if on_date > date.today():
        raise RollCallError("Roll call cannot be marked for a future date.")
    school_class = BranchClasses.query.filter_by(id=class_id, branch_id=branch_id).first()
    if school_class is None:
        raise RollCallError("That class is not on this school.")
    stream_key = _assert_stream(school_class, stream)
    if not can_mark(user, branch_id, school_class.id, stream_key):
        raise RollCallError("You are not assigned to mark roll call for this class.")
    session = _session_for_branch(branch_id, session_id)
    return school_class, session, stream_key


def _stream_for_class(branch_id, class_id, stream):
    school_class = BranchClasses.query.filter_by(id=class_id, branch_id=branch_id).first()
    if school_class is None:
        raise RollCallError("That class is not on this school.")
    return school_class.id, _assert_stream(school_class, stream)


def _assert_stream(school_class, stream):
    key = (stream or "").strip()
    names = stream_names(school_class)
    if names and key not in names:
        raise RollCallError("That stream is not on this class.")
    if not names and key:
        raise RollCallError("This class has no streams.")
    return key


def _planned_status(student, current, posted, catalog, fallback, mode):
    if mode == "present":
        return fallback, ""
    payload = (posted or {}).get(student.id) or {}
    raw_status = payload.get("status_id")
    note = str(payload.get("note") or "").strip()
    if len(note) > NOTE_LIMIT:
        note = note[:NOTE_LIMIT]
    status = catalog.get(int(raw_status)) if raw_status else None
    if status is None and current is not None and current.status_id:
        status = catalog.get(current.status_id)
        if status is not None and "note" not in payload:
            note = (current.note or "").strip()
    if status is None:
        return None, note
    if fallback is not None and status.branch_id != fallback.branch_id:
        raise RollCallError("Choose a status from this school.")
    already = current and current.status_id == status.id
    if not status.is_active and not already:
        raise RollCallError(f"{status.name} is turned off. Choose another status.")
    return status, note


def _marked_row(register, class_label, session_name):
    present = 0
    out = 0
    for mark in register.marks:
        if mark.counts_as_present:
            present += 1
        else:
            out += 1
    teacher = register.marker.fullname if register.marker else ""
    return {
        "class_id": register.class_id,
        "stream": register.stream or "",
        "session_id": register.session_id,
        "grade": _register_grade(register),
        "class_label": class_label,
        "session_name": session_name,
        "present": present,
        "out": out,
        "learners": present + out,
        "teacher": teacher,
        "locked": bool(register.locked),
    }


def _register_class_label(register):
    if register.school_class:
        grade = live_class_name(register.school_class.grade_form)
    else:
        grade = register.class_name
    stream = (register.stream or "").strip()
    return f"{grade} {stream}".strip()


def _register_session_name(register):
    if register.session and register.session.name:
        return register.session.name
    return register.session_name


def _session_card(row, grade_names, index, last_index):
    grades = grade_list(row)
    return {
        "id": row.id,
        "name": row.name,
        "weekdays": weekday_list(row),
        "days": weekday_summary(weekday_list(row)),
        "grades_label": grade_summary(grades),
        "all_grades": not grades,
        "grade_options": [
            {"label": name, "checked": format_grade_form(name) in grades}
            for name in grade_names
        ],
        "is_active": bool(row.is_active),
        "can_move_up": index > 0,
        "can_move_down": index < last_index,
    }


def _status_card(row, index, last_index):
    payload = status_payload(row)
    payload.update(
        {
            "can_move_up": index > 0,
            "can_move_down": index < last_index,
        }
    )
    return payload


def _clean_name(value, kind, limit):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        raise RollCallError(f"Give the {kind} a name.")
    if len(text) > limit:
        raise RollCallError(f"Keep the {kind} name under {limit} characters.")
    return text


def _clean_code(value):
    raw = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z]{1,3}", raw):
        raise RollCallError("Use a code of one to three letters, such as P or A.")
    return raw.upper()


def _clean_weekdays(values):
    days = []
    for item in values or []:
        try:
            day = int(item)
        except (TypeError, ValueError):
            continue
        if 0 <= day <= 6:
            days.append(day)
    days = sorted(set(days))
    if not days:
        raise RollCallError("Choose at least one day.")
    return days


def _clean_grades(branch_id, scope, values):
    if (scope or "all") != "selected":
        return None
    allowed = {format_grade_form(name): name for name in get_branch_grade_names(branch_id)}
    chosen = []
    for item in values or []:
        key = format_grade_form(item)
        if key in allowed and key not in chosen:
            chosen.append(key)
    if not chosen:
        raise RollCallError("Choose the classes for this session, or use every class.")
    return chosen


def _name_taken(model, branch_id, name, exclude_id):
    key = name.strip().lower()
    rows = model.query.filter_by(branch_id=branch_id).all()
    return any(
        row.id != exclude_id and (row.name or "").strip().lower() == key for row in rows
    )


def _code_taken(branch_id, code, exclude_id):
    rows = RollCallStatus.query.filter_by(branch_id=branch_id).all()
    key = code.upper()
    return any(row.id != exclude_id and (row.code or "").upper() == key for row in rows)


def _session_for_branch(branch_id, session_id):
    try:
        session_id = int(session_id)
    except (TypeError, ValueError) as exc:
        raise RollCallError("Choose a session first.") from exc
    row = RollCallSession.query.filter_by(id=session_id, branch_id=branch_id).first()
    if row is None:
        raise RollCallError("That session is not on this school.")
    return row


def _status_for_branch(branch_id, status_id):
    try:
        status_id = int(status_id)
    except (TypeError, ValueError) as exc:
        raise RollCallError("Choose a status first.") from exc
    row = RollCallStatus.query.filter_by(id=status_id, branch_id=branch_id).first()
    if row is None:
        raise RollCallError("That status is not on this school.")
    return row


def _make_default(status):
    others = RollCallStatus.query.filter_by(
        branch_id=status.branch_id,
        is_default=True,
    ).all()
    for other in others:
        if other.id != status.id:
            other.is_default = False
    status.is_default = True
    status.is_active = True


def _guard_deactivate(status):
    if status.is_default:
        raise RollCallError("Choose another default before turning this status off.")
    active = RollCallStatus.query.filter_by(
        branch_id=status.branch_id,
        is_active=True,
    ).count()
    if active <= 1:
        raise RollCallError("Keep at least one status teachers can use.")


def _pack_order(model, branch_id):
    rows = (
        model.query.filter_by(branch_id=branch_id)
        .order_by(model.sort_order.asc(), model.id.asc())
        .all()
    )
    for index, row in enumerate(rows, start=1):
        row.sort_order = index
    return rows


def _move(model, branch_id, row_id, direction):
    rows = _pack_order(model, branch_id)
    index = next((pos for pos, row in enumerate(rows) if row.id == int(row_id)), None)
    if index is None:
        raise RollCallError("That item is not on this school.")
    swap_with = index - 1 if direction == "up" else index + 1
    if swap_with < 0 or swap_with >= len(rows):
        return
    rows[index].sort_order, rows[swap_with].sort_order = (
        rows[swap_with].sort_order,
        rows[index].sort_order,
    )
