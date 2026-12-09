from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ....modals.branches_db import Branch
from .. import admin_bp
from ..services.parent_notices import learner_choices, send_notice
from ..services.parent_notices import sent_page as parent_sent_page
from ..services.staff_messages import (
    ALL_USERS,
    MessageError,
    can_send_messages,
    class_choices,
    delete_sent_message,
    inbox_for,
    inbox_page,
    is_full_sender,
    open_inbox_item,
    resolve_branch_id,
    send_in_app,
    sent_detail,
    sent_for,
    sent_page,
    teacher_choices,
)
from ..utils.branch_utils import (
    is_system_admin,
    load_branch_choices,
    user_can_select_branch,
)


def _page_number():
    try:
        page = int(request.args.get("page", 1))
    except (TypeError, ValueError):
        return 1
    return page if page > 0 else 1


def _selected_branch_id():
    requested = request.values.get("branch_id")
    if str(requested or "") == ALL_USERS and is_system_admin():
        return ALL_USERS
    try:
        return resolve_branch_id(current_user, requested)
    except MessageError:
        return None


def _compose_context(branch_id, draft=None):
    draft = draft or {}
    everyone = branch_id == ALL_USERS
    classes = class_choices(current_user, branch_id) if branch_id and not everyone else []
    teachers = teacher_choices(current_user, branch_id) if branch_id and not everyone else []
    full = is_full_sender(current_user)
    audience = (draft.get("audience") or "").strip()
    if everyone:
        if audience not in ("all", "admins", "super_admins"):
            audience = "all"
    elif not audience:
        audience = "class" if not full else "school"
    branch = None if everyone or not branch_id else Branch.query.get(branch_id)
    return {
        "can_send": can_send_messages(current_user),
        "full_send": full,
        "can_message_everyone": is_system_admin(),
        "message_everyone": everyone,
        "can_select_branch": user_can_select_branch(),
        "branch_choices": load_branch_choices() if user_can_select_branch() else [],
        "selected_branch_id": branch_id,
        "branch_name": "All users, every school" if everyone else (branch.branch_name if branch else ""),
        "class_choices": classes,
        "teacher_choices": teachers,
        "learner_choices": learner_choices(
            current_user, None if everyone else branch_id, draft.get("class_value", "")
        ),
        "draft": {
            "title": draft.get("title", ""),
            "body": draft.get("body", ""),
            "audience": audience,
            "class_value": draft.get("class_value", ""),
            "teacher_id": draft.get("teacher_id", ""),
            "student_id": draft.get("student_id", ""),
        },
    }


@admin_bp.route("/messages", methods=["GET", "POST"])
@login_required
def messages():
    if request.method == "POST":
        draft = {
            "title": request.form.get("title", ""),
            "body": request.form.get("body", ""),
            "audience": request.form.get("audience", ""),
            "class_value": request.form.get("class_value", ""),
            "teacher_id": request.form.get("teacher_id", ""),
            "student_id": request.form.get("student_id", ""),
        }
        parent_audience = {
            "parents_school": "school",
            "parents_class": "class",
            "parents_learner": "learner",
        }
        try:
            if draft["audience"] in parent_audience:
                send_notice(
                    current_user,
                    branch_id=request.form.get("branch_id"),
                    audience=parent_audience[draft["audience"]],
                    title=draft["title"],
                    body=draft["body"],
                    class_value=draft["class_value"],
                    student_id=draft["student_id"],
                )
                flash("Notice sent to parents.", "success")
                return redirect(url_for("admin.messages", tab="sent", to="parents"))
            send_in_app(
                current_user,
                branch_id=request.form.get("branch_id"),
                audience=request.form.get("audience"),
                title=draft["title"],
                body=draft["body"],
                teacher_id=request.form.get("teacher_id"),
                class_value=request.form.get("class_value"),
                channel=request.form.get("channel") or "in_app",
            )
        except MessageError as error:
            flash(str(error), "danger")
            if not can_send_messages(current_user):
                return redirect(url_for("admin.messages", tab="inbox"))
            branch_id = _selected_branch_id()
            return render_template(
                "admin_templates/messages.html",
                tab="compose",
                sent_to="staff",
                inbox=inbox_for(current_user),
                sent=sent_for(current_user),
                **_compose_context(branch_id, draft),
            )
        flash("Message sent.", "success")
        return redirect(
            url_for(
                "admin.messages",
                tab="compose",
                branch_id=request.form.get("branch_id"),
            )
        )

    allowed = {"inbox"}
    can_send = can_send_messages(current_user)
    if can_send:
        allowed.update({"compose", "sent"})
    tab = request.args.get("tab")
    if not tab and can_send:
        return redirect(url_for("admin.messages", tab="compose"))
    if tab not in allowed:
        tab = "inbox"
    page = _page_number()
    branch_id = _selected_branch_id() if can_send else None
    sent_to = "parents" if can_send and request.args.get("to") == "parents" else "staff"
    inbox = inbox_page(current_user, page if tab == "inbox" else 1)
    if tab == "sent" and sent_to == "parents":
        sent = parent_sent_page(current_user, page)
    else:
        sent = sent_page(current_user, page if tab == "sent" else 1)
    active = inbox if tab == "inbox" else sent if tab == "sent" else None
    if active is not None and active.pages and page > active.pages:
        extra = {"to": "parents"} if sent_to == "parents" else {}
        return redirect(url_for("admin.messages", tab=tab, page=active.pages, **extra))
    query_draft = {
        "audience": request.args.get("audience", ""),
        "class_value": request.args.get("class_value", ""),
        "student_id": request.args.get("student_id", ""),
    }
    return render_template(
        "admin_templates/messages.html",
        tab=tab,
        sent_to=sent_to,
        inbox=inbox,
        sent=sent,
        **_compose_context(branch_id, query_draft),
    )


@admin_bp.route("/messages/inbox/<int:recipient_id>")
@login_required
def message_inbox_item(recipient_id):
    item = open_inbox_item(current_user, recipient_id)
    if item is None:
        flash("That message is not in your inbox.", "warning")
        return redirect(url_for("admin.messages", tab="inbox"))
    return render_template("admin_templates/message_detail.html", item=item)


@admin_bp.route("/messages/sent/<int:message_id>")
@login_required
def message_sent(message_id):
    message = sent_detail(current_user, message_id)
    if message is None:
        flash("That sent message was not found.", "warning")
        return redirect(url_for("admin.messages", tab="sent"))
    opened = sum(1 for row in message.recipients if row.opened_at)
    return render_template(
        "admin_templates/message_sent.html",
        message=message,
        sent_count=len(message.recipients),
        opened_count=opened,
    )


@admin_bp.route("/messages/sent/<int:message_id>/delete", methods=["POST"])
@login_required
def message_sent_delete(message_id):
    try:
        deleted = delete_sent_message(current_user, message_id)
    except MessageError as error:
        flash(str(error), "danger")
        return redirect(url_for("admin.messages", tab="sent"))
    if deleted:
        flash("Message deleted.", "success")
    else:
        flash("That sent message was not found.", "warning")
    return redirect(url_for("admin.messages", tab="sent"))
