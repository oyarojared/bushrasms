from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import admin_bp
from ..services.parent_notices import MessageError, delete_sent_notice, sent_detail
from ..services.staff_messages import can_send_messages


@admin_bp.route("/parent-notices", methods=["GET", "POST"])
@login_required
def parent_notices():
    """Older address. Parent messages now live under Messages."""
    if request.args.get("tab") == "sent":
        return redirect(url_for("admin.messages", tab="sent", to="parents"))
    return redirect(url_for("admin.messages", tab="compose"))


@admin_bp.route("/parent-notices/sent/<int:notice_id>")
@login_required
def parent_notice_sent(notice_id):
    if not can_send_messages(current_user):
        flash("You cannot send notices to parents.", "warning")
        return redirect(url_for("admin.admin_dash"))
    notice = sent_detail(current_user, notice_id)
    if notice is None:
        flash("That sent notice was not found.", "warning")
        return redirect(url_for("admin.messages", tab="sent", to="parents"))
    opened = sum(1 for row in notice.recipients if row.opened_at)
    return render_template(
        "admin_templates/parent_notice_sent.html",
        notice=notice,
        sent_count=len(notice.recipients),
        opened_count=opened,
    )


@admin_bp.route("/parent-notices/sent/<int:notice_id>/delete", methods=["POST"])
@login_required
def parent_notice_sent_delete(notice_id):
    if not can_send_messages(current_user):
        flash("You cannot send notices to parents.", "warning")
        return redirect(url_for("admin.admin_dash"))
    try:
        deleted = delete_sent_notice(current_user, notice_id)
    except MessageError as error:
        flash(str(error), "danger")
        return redirect(url_for("admin.messages", tab="sent", to="parents"))
    if deleted:
        flash("Notice deleted.", "success")
    else:
        flash("That sent notice was not found.", "warning")
    return redirect(url_for("admin.messages", tab="sent", to="parents"))
