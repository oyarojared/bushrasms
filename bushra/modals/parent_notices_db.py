from datetime import datetime

from . import db


class ParentNotice(db.Model):
    """One notice an admin sent to parent accounts. It is not an SMS."""

    __tablename__ = "parent_notices"

    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(
        db.Integer,
        db.ForeignKey("teachers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    branch_id = db.Column(
        db.Integer,
        db.ForeignKey("branches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title = db.Column(db.String(160), nullable=False)
    body = db.Column(db.Text, nullable=False)
    audience_label = db.Column(db.String(200), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    sender = db.relationship("Teacher", foreign_keys=[sender_id])
    branch = db.relationship("Branch")
    recipients = db.relationship(
        "ParentNoticeRecipient",
        back_populates="notice",
        cascade="all, delete-orphan",
        order_by="ParentNoticeRecipient.id",
    )


class ParentNoticeRecipient(db.Model):
    """One parent's copy of a notice, including when they opened it."""

    __tablename__ = "parent_notice_recipients"

    id = db.Column(db.Integer, primary_key=True)
    notice_id = db.Column(
        db.Integer,
        db.ForeignKey("parent_notices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_id = db.Column(
        db.Integer,
        db.ForeignKey("parents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    opened_at = db.Column(db.DateTime, nullable=True)

    notice = db.relationship("ParentNotice", back_populates="recipients")
    parent = db.relationship("Parent", foreign_keys=[parent_id])

    __table_args__ = (
        db.UniqueConstraint(
            "notice_id", "parent_id", name="uq_parent_notice_recipient"
        ),
    )
