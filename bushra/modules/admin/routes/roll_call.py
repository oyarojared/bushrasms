"""Pages for marking roll call and setting a school's sessions."""

from io import BytesIO
from datetime import date
import re

from flask import flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from flask_wtf import FlaskForm

from ....modals import db
from ....modals.branches_db import Branch
from .. import admin_bp
from ..services.roll_call import (
    RollCallError,
    assignment_for,
    can_manage,
    ensure_setup,
    mark_sheet,
    parse_slot_token,
    recent_mark_date,
    find_register,
    learner_attendance,
    class_totals,
    day_sheet,
    week_sheet,
    slot_session_states,
    save_marks,
    save_session,
    save_status,
    saved_label,
    schedule_lines,
    sessions_for,
    set_locked,
    settings_view,
    slots_for_user,
    assign_marker,
    remove_marker,
    today_board,
    delete_session,
    delete_status,
    move_session,
    move_status,
    can_mark,
)
from ..services.pdf_render import html_to_pdf_bytes
from ..utils.branch_utils import get_accessible_branches_query, locked_branch_id


class _RollCallForm(FlaskForm):
    """Empty form so the pages can post a CSRF token."""


@admin_bp.route("/roll-call", methods=["GET", "POST"])
@login_required
def roll_call():
    form = _RollCallForm()
    if request.method == "POST" and not form.validate():
        flash("Could not save that form. Refresh the page and try again.", "danger")
        return redirect(url_for("admin.roll_call"))

    context = _common("mark")
    branch = context["branch"]
    if branch is None:
        return _render_mark(form, context)

    overlay = None
    if request.method == "POST":
        ajax = _is_ajax()
        try:
            message, on_date, class_id, stream, session_id = _handle_mark_post(branch)
            db.session.commit()
            flash(message, "success")
            if ajax:
                return jsonify({"message": message})
            return redirect(
                _mark_link(branch.id, on_date, class_id, stream, session_id)
            )
        except RollCallError as exc:
            db.session.rollback()
            if ajax:
                return jsonify({"error": str(exc)}), 400
            flash(str(exc), "danger")
            overlay = _posted_marks(request.form)
            context = _common("mark")
            branch = context["branch"]
            if branch is None:
                return _render_mark(form, context)

    context["show_slot"] = True
    sheet_context = _mark_context(branch, context["on_date"], overlay)
    return _render_mark(form, context, sheet_context)


@admin_bp.route("/roll-call/today")
@login_required
def roll_call_today():
    context = _common("today")
    branch = context["branch"]
    if branch is None or not context["can_manage"]:
        flash("Only a school admin can open the roll call for the whole school.", "warning")
        return redirect(url_for("admin.roll_call", **_query(context)))
    board = today_board(branch.id, context["on_date"])
    for item in board["unmarked"] + board["marked"] + board["absentees"]:
        item["url"] = _mark_link(
            branch.id,
            context["on_date"],
            item["class_id"],
            item["stream"],
            item["session_id"],
        )
    return render_template("roll_call/today.html", board=board, **context)


@admin_bp.route("/roll-call/pdf")
@login_required
def roll_call_pdf():
    context = _common("mark")
    branch = context["branch"]
    if branch is None:
        return _roll_call_fail("Your account is not linked to a school yet.", context)
    try:
        class_id, stream = parse_slot_token(request.args.get("slot"))
        if not can_mark(current_user, branch.id, class_id, stream or ""):
            raise RollCallError("You are not assigned to mark roll call for this class.")
        sheet = day_sheet(branch, class_id, stream, context["on_date"])
    except RollCallError as exc:
        return _roll_call_fail(str(exc), context)
    pdf = html_to_pdf_bytes(render_template("roll_call/sheet_pdf.html", **sheet))
    filename = _pdf_filename(sheet["school"], sheet["class_label"], context["on_date"])
    return _roll_call_pdf(pdf, filename)


@admin_bp.route("/roll-call/pdf/week")
@login_required
def roll_call_week_pdf():
    context = _common("mark")
    branch = context["branch"]
    if branch is None:
        return _roll_call_fail("Your account is not linked to a school yet.", context)
    if not can_manage(current_user, branch.id):
        return _roll_call_fail(
            "Only a school admin can download the weekly roll call.", context
        )
    try:
        class_id, stream = parse_slot_token(request.args.get("slot"))
        pack = week_sheet(branch, class_id, stream, context["on_date"])
    except RollCallError as exc:
        return _roll_call_fail(str(exc), context)
    pdf = html_to_pdf_bytes(render_template("roll_call/sheet_pdf.html", **pack))
    filename = _pdf_filename(pack["school"], pack["class_label"], pack["week_label"] + " week")
    return _roll_call_pdf(pdf, filename)


def _is_ajax():
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _roll_call_fail(message, context):
    if _is_ajax():
        return jsonify({"error": message}), 400
    flash(message, "warning")
    return redirect(url_for("admin.roll_call", **_query(context)))


def _roll_call_pdf(pdf, filename):
    return send_file(
        BytesIO(pdf),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=filename,
    )


def _pdf_filename(school, class_label, label):
    text = label.isoformat() if hasattr(label, "isoformat") else str(label)
    raw = f"{school} {class_label} {text} roll call"
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_")
    return f"{cleaned or 'roll_call'}.pdf"


@admin_bp.route("/roll-call/settings", methods=["GET", "POST"])
@login_required
def roll_call_settings():
    form = _RollCallForm()
    if request.method == "POST" and not form.validate():
        flash("Could not save that form. Refresh the page and try again.", "danger")
        return redirect(url_for("admin.roll_call_settings"))

    context = _common("settings")
    branch = context["branch"]
    if branch is None or not context["can_manage"]:
        flash("Only a school admin can change roll call settings.", "warning")
        return redirect(url_for("admin.roll_call", **_query(context)))

    if request.method == "POST":
        action = request.form.get("action") or ""
        try:
            _handle_settings_post(branch.id, action)
            db.session.commit()
            flash(_settings_message(action), "success")
        except RollCallError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
        return redirect(url_for("admin.roll_call_settings", branch_id=branch.id))

    context["show_date"] = False
    context["show_slot"] = False
    view = settings_view(branch.id)
    return render_template(
        "roll_call/settings.html",
        roll_form=form,
        **context,
        **view,
    )


def _handle_mark_post(branch):
    action = request.form.get("action") or "save"
    on_date = _posted_date()
    class_id, stream = parse_slot_token(request.form.get("slot"))
    session_id = request.form.get("session_id", type=int)
    if action == "lock":
        message = set_locked(
            current_user, branch.id, class_id, stream, session_id, on_date, True
        )
    elif action == "unlock":
        message = set_locked(
            current_user, branch.id, class_id, stream, session_id, on_date, False
        )
    elif action == "present":
        message = save_marks(
            current_user,
            branch.id,
            class_id,
            stream,
            session_id,
            on_date,
            {},
            mode="present",
        )
    else:
        message = save_marks(
            current_user,
            branch.id,
            class_id,
            stream,
            session_id,
            on_date,
            _posted_marks(request.form),
            mode="save",
        )
    return message, on_date, class_id, stream, session_id


def _handle_settings_post(branch_id, action):
    if action == "add_session":
        save_session(branch_id, _session_form(updating=False))
        return
    if action == "update_session":
        save_session(
            branch_id,
            _session_form(updating=True),
            session_id=request.form.get("session_id", type=int),
        )
        return
    if action in {"move_up", "move_down"} and request.form.get("session_id"):
        move_session(
            branch_id,
            request.form.get("session_id", type=int),
            "up" if action == "move_up" else "down",
        )
        return
    if action == "delete_session":
        delete_session(branch_id, request.form.get("session_id", type=int))
        return
    if action == "add_status":
        save_status(branch_id, _status_form(updating=False))
        return
    if action == "update_status":
        save_status(
            branch_id,
            _status_form(updating=True),
            status_id=request.form.get("status_id", type=int),
        )
        return
    if action in {"move_up", "move_down"} and request.form.get("status_id"):
        move_status(
            branch_id,
            request.form.get("status_id", type=int),
            "up" if action == "move_up" else "down",
        )
        return
    if action == "delete_status":
        delete_status(branch_id, request.form.get("status_id", type=int))
        return
    if action == "assign_marker":
        class_id, stream = parse_slot_token(request.form.get("slot"))
        assign_marker(branch_id, class_id, stream, request.form.get("teacher_id"))
        return
    if action == "remove_marker":
        remove_marker(branch_id, request.form.get("marker_id"))
        return
    raise RollCallError("That action is not available.")


def _session_form(updating):
    return {
        "name": request.form.get("name"),
        "weekdays": request.form.getlist("weekdays"),
        "grade_scope": request.form.get("grade_scope") or "all",
        "grades": request.form.getlist("grades"),
        "is_active": True if not updating else request.form.get("is_active") == "1",
    }


def _status_form(updating):
    return {
        "name": request.form.get("name"),
        "code": request.form.get("code"),
        "counts_as_present": request.form.get("counts_as_present") == "1",
        "requires_note": request.form.get("requires_note") == "1",
        "is_default": request.form.get("is_default") == "1",
        "is_active": True if not updating else request.form.get("is_active") == "1",
    }


def _settings_message(action):
    if action == "add_session":
        return "Session added."
    if action == "update_session":
        return "Session saved."
    if action == "delete_session":
        return "Session removed."
    if action == "add_status":
        return "Status added."
    if action == "update_status":
        return "Status saved."
    if action == "delete_status":
        return "Status removed."
    if action in {"move_up", "move_down"}:
        return "Order saved."
    if action == "assign_marker":
        return "This teacher can now mark roll call for that class."
    if action == "remove_marker":
        return "That roll call assignment was removed."
    return "Saved."


def _render_mark(form, context, sheet_context=None):
    payload = dict(context)
    if sheet_context:
        payload.update(sheet_context)
    payload.setdefault("attendance", {})
    payload.setdefault("totals", {"extra": [], "sessions": []})
    return render_template("roll_call/mark.html", roll_form=form, **payload)


def _common(page):
    branches = (
        get_accessible_branches_query(current_user)
        .order_by(Branch.branch_name.asc())
        .all()
    )
    on_date, warning = _choose_date()
    if warning and request.method == "GET":
        flash(warning, "warning")
    branch = _choose_branch(branches)
    if branch is not None and ensure_setup(branch.id):
        db.session.commit()
    urls = _urls(branch.id, on_date) if branch is not None else {
        "mark_url": url_for("admin.roll_call"),
        "today_url": url_for("admin.roll_call_today"),
        "settings_url": url_for("admin.roll_call_settings"),
    }
    return {
        "branches": branches,
        "branch": branch,
        "branch_id": branch.id if branch else None,
        "on_date": on_date,
        "date_iso": on_date.isoformat(),
        "today_iso": date.today().isoformat(),
        "date_label": on_date.strftime("%A, %d %b %Y"),
        "weekday_label": on_date.strftime("%A"),
        "can_manage": bool(branch and can_manage(current_user, branch.id)),
        "page": page,
        "title": "Roll call",
        "show_date": True,
        "show_slot": False,
        **urls,
    }


def _mark_context(branch, on_date, overlay):
    assignment = None
    if request.method == "GET":
        assignment = assignment_for(current_user, request.args.get("assignment", type=int))
        if assignment and int(assignment.branch_id) != int(branch.id):
            assignment = None
    slots, slot = _choose_slot(branch, assignment)
    sessions = []
    selected_session = None
    sheet = {"register": None, "rows": [], "statuses": [], "default_status": None}
    if slot:
        sessions, selected_session = _choose_session(branch.id, on_date, slot)
        if selected_session:
            sheet = mark_sheet(
                branch.id,
                slot["class_id"],
                slot["stream"],
                selected_session.id,
                on_date,
            )
            if overlay and request.form.get("action") != "present":
                _apply_overlay(sheet["rows"], overlay, sheet["statuses"])
    register = sheet["register"]
    editable = bool(sheet["rows"] and sheet["statuses"] and selected_session)
    if register and register.locked and not can_manage(current_user, branch.id):
        editable = False
    by_status = {item["id"]: item for item in sheet["statuses"]}
    out_count = 0
    unmarked_count = 0
    for row in sheet["rows"]:
        status = by_status.get(row["status_id"])
        if status is None:
            unmarked_count += 1
        elif not status["counts_as_present"]:
            out_count += 1
    earlier = recent_mark_date(branch.id, on_date)
    attendance = {}
    if slot and sheet["rows"] and sessions:
        attendance = learner_attendance(
            branch.id,
            slot["class_id"],
            slot["stream"],
            on_date,
            sessions,
            [row["id"] for row in sheet["rows"]],
            selected_session.id if selected_session else None,
        )
    saved_states = {}
    totals = {"extra": [], "sessions": []}
    if slot:
        saved_states = slot_session_states(
            branch.id, slot["class_id"], slot["stream"], on_date
        )
        if sessions:
            totals = class_totals(
                branch.id,
                slot["class_id"],
                slot["stream"],
                on_date,
                sessions,
                [row["id"] for row in sheet["rows"]],
            )
    return {
        "slots": slots,
        "selected_slot": slot,
        "selected_token": slot["token"] if slot else "",
        "sessions": [
            {
                "id": session.id,
                "name": session.name,
                "active": selected_session is not None and session.id == selected_session.id,
                "state": _session_state(
                    session.id,
                    selected_session,
                    register,
                    out_count,
                    saved_states,
                ),
                "url": _mark_link(
                    branch.id,
                    on_date,
                    slot["class_id"],
                    slot["stream"],
                    session.id,
                ),
            }
            for session in sessions
        ] if slot else [],
        "session_id": selected_session.id if selected_session else None,
        "rows": [
            {
                **row,
                "alert": (attendance.get(row["id"]) or {}).get("alert") or "",
                "report": attendance.get(row["id"])
                or {"today": [], "summary": [], "columns": [], "days": [], "alert": ""},
            }
            for row in sheet["rows"]
        ],
        "attendance": attendance,
        "statuses": sheet["statuses"],
        "default_name": (sheet["default_status"] or {}).get("name") or "Present",
        "default_status_id": (sheet["default_status"] or {}).get("id"),
        "register_saved": register is not None,
        "register_locked": bool(register and register.locked),
        "saved_label": saved_label(register),
        "editable": editable,
        "learner_count": len(sheet["rows"]),
        "out_count": out_count,
        "unmarked_count": unmarked_count,
        "totals": totals,
        "schedule": schedule_lines(branch.id),
        "recent_date": earlier,
        "recent_url": (
            url_for(
                "admin.roll_call",
                branch_id=branch.id,
                date=earlier.isoformat(),
                slot=slot["token"] if slot else None,
            )
            if earlier
            else None
        ),
    }


def _session_state(session_id, selected_session, register, out_count, saved_states):
    active = selected_session is not None and session_id == selected_session.id
    if active:
        if register is None:
            return "Not marked"
        if register.locked:
            return "Locked"
        if out_count:
            return f"{out_count} not present"
        return "All present"
    return saved_states.get(session_id) or "Not marked"


def _choose_branch(branches):
    if not branches:
        return None
    raw = _field("branch_id", int)
    if raw:
        match = next((row for row in branches if row.id == raw), None)
        if match:
            return match
    if request.method == "GET" and not request.args.get("slot"):
        assignment = assignment_for(current_user, request.args.get("assignment", type=int))
        if assignment:
            match = next((row for row in branches if row.id == assignment.branch_id), None)
            if match:
                return match
    locked = locked_branch_id(current_user)
    if locked:
        match = next((row for row in branches if row.id == locked), None)
        if match:
            return match
    return branches[0]


def _choose_slot(branch, assignment):
    slots = slots_for_user(current_user, branch.id)
    token = _field("slot")
    if not token and assignment is not None:
        token = f"{assignment.class_id}::{assignment.stream or ''}"
    chosen = next((slot for slot in slots if slot["token"] == token), None)
    if chosen is None and slots:
        chosen = slots[0]
    return slots, chosen


def _choose_session(branch_id, on_date, slot):
    applicable = sessions_for(branch_id, on_date, slot["grade_form"])
    requested = _field("session_id", int)
    selected = next((row for row in applicable if row.id == requested), None)
    if selected is None and requested:
        register = find_register(
            branch_id,
            slot["class_id"],
            slot["stream"],
            requested,
            on_date,
        )
        if register is not None and register.session is not None:
            applicable = applicable + [register.session]
            selected = register.session
    if selected is None and applicable:
        selected = applicable[0]
    return applicable, selected


def _field(name, caster=None):
    source = request.form if request.method == "POST" else request.args
    if caster is int:
        return source.get(name, type=int)
    return source.get(name)


def _choose_date():
    raw = request.args.get("date") if request.method == "GET" else None
    if request.method == "POST" and request.form.get("date"):
        raw = request.form.get("date")
    return _parse_date(raw)


def _posted_date():
    on_date, warning = _parse_date(request.form.get("date"))
    if warning:
        raise RollCallError(warning)
    return on_date


def _parse_date(raw):
    if not raw:
        return date.today(), None
    try:
        parsed = date.fromisoformat(str(raw)[:10])
    except ValueError:
        return date.today(), "That date is not valid."
    if parsed > date.today():
        return date.today(), "Roll call cannot be marked for a future date."
    return parsed, None


def _posted_marks(form):
    marks = {}
    for key in form:
        if key.startswith("status_"):
            student_id = _suffix_id(key)
            if student_id is None:
                continue
            try:
                status_id = int(form.get(key))
            except (TypeError, ValueError):
                continue
            marks.setdefault(student_id, {})["status_id"] = status_id
        elif key.startswith("note_"):
            student_id = _suffix_id(key)
            if student_id is None:
                continue
            marks.setdefault(student_id, {})["note"] = form.get(key) or ""
    return marks


def _suffix_id(key):
    try:
        return int(key.split("_", 1)[1])
    except (IndexError, ValueError):
        return None


def _apply_overlay(rows, posted, statuses):
    by_status = {item["id"]: item for item in statuses}
    for row in rows:
        payload = posted.get(row["id"])
        if not payload:
            continue
        if payload.get("status_id") in by_status:
            status = by_status[payload["status_id"]]
            row["status_id"] = status["id"]
            row["status_name"] = status["name"]
            row["tone"] = status["tone"]
        if "note" in payload:
            row["note"] = payload.get("note") or ""


def _urls(branch_id, on_date):
    base = {"branch_id": branch_id, "date": on_date.isoformat()}
    return {
        "mark_url": url_for("admin.roll_call", **base),
        "today_url": url_for("admin.roll_call_today", **base),
        "settings_url": url_for("admin.roll_call_settings", branch_id=branch_id),
    }


def _mark_link(branch_id, on_date, class_id, stream, session_id):
    return url_for(
        "admin.roll_call",
        branch_id=branch_id,
        date=on_date.isoformat(),
        slot=f"{class_id}::{stream or ''}",
        session_id=session_id,
    )


def _query(context):
    if not context.get("branch_id"):
        return {}
    return {"branch_id": context["branch_id"], "date": context["date_iso"]}
