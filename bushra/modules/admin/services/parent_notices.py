"""In-app notices from a school admin to parent accounts. SMS is not sent."""

from datetime import datetime

from flask import current_app
from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload, subqueryload

from ....modals import db
from ....modals.branches_db import BranchClasses
from ....modals.parent_notices_db import ParentNotice, ParentNoticeRecipient
from ....modals.parents_db import ParentChild
from ....modals.students_db import Student
from .parents import canonical_parent_phone, sync_parent_for_student
from .staff_messages import MessageError, can_send_messages, class_choices, resolve_branch_id


PAGE_SIZE = 10


def unread_count(parent):
    """Unopened notices. A missing table must not take down the parent portal."""
    if not getattr(parent, "is_authenticated", False) or not getattr(
        parent, "is_parent", False
    ):
        return 0
    try:
        return ParentNoticeRecipient.query.filter_by(
            parent_id=parent.id, opened_at=None
        ).count()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Parent notice count failed")
        return 0


def _inbox_query(parent):
    return (
        ParentNoticeRecipient.query.options(
            joinedload(ParentNoticeRecipient.notice).joinedload(ParentNotice.branch),
            joinedload(ParentNoticeRecipient.notice).joinedload(ParentNotice.sender),
        )
        .join(ParentNotice)
        .filter(ParentNoticeRecipient.parent_id == parent.id)
        .order_by(ParentNotice.created_at.desc(), ParentNoticeRecipient.id.desc())
    )


def recent_notices(parent, limit=3):
    try:
        return _inbox_query(parent).limit(limit).all()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Parent notices could not be loaded")
        return []


def notice_total(parent):
    try:
        return _inbox_query(parent).count()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Parent notice total failed")
        return 0


def inbox_page(parent, page, per_page=PAGE_SIZE):
    try:
        return _inbox_query(parent).paginate(
            page=page, per_page=per_page, error_out=False
        )
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Parent notice inbox failed")
        return None


def open_notice(parent, recipient_id):
    try:
        item = (
            ParentNoticeRecipient.query.options(
                joinedload(ParentNoticeRecipient.notice).joinedload(ParentNotice.branch),
                joinedload(ParentNoticeRecipient.notice).joinedload(ParentNotice.sender),
            )
            .filter_by(id=recipient_id, parent_id=parent.id)
            .first()
        )
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Parent notice could not be opened")
        return None
    if item is None:
        return None
    if item.opened_at is None:
        item.opened_at = datetime.utcnow()
        db.session.commit()
    return item


def _sent_query(user):
    return (
        ParentNotice.query.options(subqueryload(ParentNotice.recipients))
        .filter_by(sender_id=user.id)
        .order_by(ParentNotice.created_at.desc())
    )


def _sent_rows(notices):
    rows = []
    for notice in notices:
        recipients = list(notice.recipients)
        rows.append(
            {
                "notice": notice,
                "sent_count": len(recipients),
                "opened_count": sum(1 for row in recipients if row.opened_at),
            }
        )
    return rows


def sent_page(user, page, per_page=PAGE_SIZE):
    pagination = _sent_query(user).paginate(
        page=page, per_page=per_page, error_out=False
    )
    pagination.items = _sent_rows(pagination.items)
    return pagination


def sent_detail(user, notice_id):
    return (
        ParentNotice.query.options(
            joinedload(ParentNotice.recipients).joinedload(ParentNoticeRecipient.parent)
        )
        .filter_by(id=notice_id, sender_id=user.id)
        .first()
    )


def delete_sent_notice(user, notice_id):
    """Remove a notice this admin sent, including every parent's copy."""
    try:
        notice = ParentNotice.query.filter_by(
            id=notice_id, sender_id=user.id
        ).first()
        if notice is None:
            return False
        db.session.delete(notice)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Could not delete parent notice %s for user %s",
            notice_id,
            user.id,
        )
        raise MessageError("Could not delete that notice. Please try again.")
    return True


def learner_choices(user, branch_id, class_value):
    """Learners in one class who have a parent phone or a portal account."""
    if not branch_id or not class_value:
        return []
    try:
        class_id, stream = _parse_class_value(class_value)
    except MessageError:
        return []
    if not _class_is_allowed(user, branch_id, class_id, stream):
        return []
    students = _enrolled_students(branch_id).filter(Student.class_id == class_id)
    students = _stream_filter(students, stream).order_by(Student.fullname.asc()).all()
    if not students:
        return []
    linked_ids = {
        row.student_id
        for row in ParentChild.query.filter(
            ParentChild.student_id.in_([student.id for student in students])
        ).all()
    }
    return [
        {"id": student.id, "name": student.fullname}
        for student in students
        if student.id in linked_ids or str(student.parent_phone or "").strip()
    ]


def send_notice(
    user,
    *,
    branch_id,
    audience,
    title,
    body,
    class_value=None,
    student_id=None,
):
    if not can_send_messages(user):
        raise MessageError("You cannot send notices to parents.")

    title = (title or "").strip()
    body = (body or "").strip()
    if not title:
        raise MessageError("Add a title.")
    if len(title) > 160:
        raise MessageError("The title must be 160 characters or fewer.")
    if not body:
        raise MessageError("Write the notice.")
    if len(body) > 2000:
        raise MessageError("The notice must be 2,000 characters or fewer.")

    branch_id = resolve_branch_id(user, branch_id)
    parents, audience_label = _recipients_for(
        user,
        branch_id,
        audience,
        class_value=class_value,
        student_id=student_id,
    )

    notice = ParentNotice(
        sender_id=user.id,
        branch_id=branch_id,
        title=title,
        body=body,
        audience_label=audience_label,
        created_at=datetime.utcnow(),
    )
    try:
        db.session.add(notice)
        db.session.flush()
        for parent in parents:
            db.session.add(
                ParentNoticeRecipient(notice_id=notice.id, parent_id=parent.id)
            )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Could not send parent notice")
        raise MessageError("Could not send that notice. Please try again.")
    return notice


def _recipients_for(user, branch_id, audience, class_value=None, student_id=None):
    audience = (audience or "").strip()
    if audience == "school":
        students = _enrolled_students(branch_id).order_by(Student.fullname.asc()).all()
        school = students[0].branch.branch_name if students and students[0].branch else _branch_name(branch_id)
        return _parents_in_group(students), f"All parents at {school}"

    if audience == "class":
        class_id, stream = _parse_class_value(class_value)
        if not _class_is_allowed(user, branch_id, class_id, stream):
            raise MessageError("Choose a class in this school.")
        students = _enrolled_students(branch_id).filter(Student.class_id == class_id)
        students = _stream_filter(students, stream).all()
        return _parents_in_group(students), f"Parents of {_class_label(class_id, stream)}"

    if audience == "learner":
        class_id, stream = _parse_class_value(class_value)
        if not _class_is_allowed(user, branch_id, class_id, stream):
            raise MessageError("Choose a class in this school.")
        try:
            chosen_id = int(student_id)
        except (TypeError, ValueError):
            raise MessageError("Choose a learner.")
        student = (
            _enrolled_students(branch_id)
            .filter(Student.id == chosen_id, Student.class_id == class_id)
        )
        student = _stream_filter(student, stream).first()
        if student is None:
            raise MessageError("Choose a learner in that class.")
        return _parents_in_group([student]), f"{student.fullname}'s parent"

    raise MessageError("Choose who should receive this notice.")


def _branch_name(branch_id):
    from ....modals.branches_db import Branch

    branch = Branch.query.get(branch_id)
    return branch.branch_name if branch is not None else "this school"


def _enrolled_students(branch_id):
    return Student.query.filter(
        Student.branch_id == branch_id,
        or_(
            Student.enrollment_status.is_(None),
            Student.enrollment_status != "completed",
        ),
    )


def _attach_missing_portal_accounts(students):
    """Turn parent phones already stored on these learners into portal logins."""
    changed = False
    for student in students:
        if canonical_parent_phone(student.parent_phone):
            sync_parent_for_student(student)
            changed = True
    if changed:
        db.session.flush()


def _parents_in_group(students):
    _attach_missing_portal_accounts(students)
    parents = _parents_for(students)
    if parents:
        return parents
    if any(str(student.parent_phone or "").strip() for student in students):
        raise MessageError(
            "Parent numbers are saved on those learners, but none is a full mobile number such as 0712345678, so no parent sign-in exists."
        )
    raise MessageError(
        "No parent portal account is linked to that group. Add the parent phone on the learner first."
    )


def _stream_filter(query, stream):
    if stream:
        return query.filter(Student.stream == stream)
    return query.filter(or_(Student.stream.is_(None), Student.stream == ""))


def _parents_for(students):
    student_ids = [student.id for student in students]
    if not student_ids:
        return []
    links = (
        ParentChild.query.options(joinedload(ParentChild.parent))
        .filter(ParentChild.student_id.in_(student_ids))
        .all()
    )
    parents = []
    seen = set()
    for link in links:
        if link.parent is None or link.parent_id in seen:
            continue
        seen.add(link.parent_id)
        parents.append(link.parent)
    parents.sort(key=lambda parent: (parent.fullname or "").casefold())
    return parents


def _class_is_allowed(user, branch_id, class_id, stream):
    allowed = {
        (int(row["value"].split("|", 1)[0]), row["value"].split("|", 1)[1])
        for row in class_choices(user, branch_id)
        if "|" in row["value"]
    }
    return (class_id, stream) in allowed


def _class_label(class_id, stream):
    school_class = BranchClasses.query.get(class_id)
    label = school_class.grade_form if school_class is not None else "Class"
    if stream:
        label = f"{label} — {stream}"
    return label


def _parse_class_value(class_value):
    raw = (class_value or "").strip()
    if "|" not in raw:
        raise MessageError("Choose a class.")
    class_part, stream = raw.split("|", 1)
    try:
        class_id = int(class_part)
    except ValueError:
        raise MessageError("Choose a class.")
    return class_id, stream
