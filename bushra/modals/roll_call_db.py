"""Roll call stored per school, not as fixed columns.

A school defines its own sessions (Morning, Before break, After lunch)
and its own statuses (Present, Late, Absent). A register is one class,
one stream, one date, and one of those sessions.
"""

from datetime import datetime

from . import db


class RollCallSetup(db.Model):
    """Marks that a school has already received its starting sessions."""

    __tablename__ = "roll_call_setup"

    id = db.Column(db.Integer, primary_key=True)
    branch_id = db.Column(
        db.Integer,
        db.ForeignKey("branches.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    created_at = db.Column(db.DateTime, default=datetime.now)


class RollCallSession(db.Model):
    """One named roll call a school takes, on the days it chooses."""

    __tablename__ = "roll_call_sessions"

    id = db.Column(db.Integer, primary_key=True)
    branch_id = db.Column(
        db.Integer,
        db.ForeignKey("branches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = db.Column(db.String(40), nullable=False)
    sort_order = db.Column(db.Integer, nullable=False, default=1)
    # Weekday numbers, Monday = 0. Empty means the session never appears.
    weekdays = db.Column(db.JSON, nullable=False)
    # Null or empty means every class. Otherwise formatted grade names.
    grade_forms = db.Column(db.JSON, nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    registers = db.relationship("RollCallRegister", back_populates="session")

    def __repr__(self):
        return f"<RollCallSession {self.name} branch={self.branch_id}>"


class RollCallStatus(db.Model):
    """A school's own mark, such as Present, Late, or Sick."""

    __tablename__ = "roll_call_statuses"

    id = db.Column(db.Integer, primary_key=True)
    branch_id = db.Column(
        db.Integer,
        db.ForeignKey("branches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = db.Column(db.String(24), nullable=False)
    code = db.Column(db.String(3), nullable=False)
    counts_as_present = db.Column(db.Boolean, nullable=False, default=False)
    requires_note = db.Column(db.Boolean, nullable=False, default=False)
    is_default = db.Column(db.Boolean, nullable=False, default=False)
    sort_order = db.Column(db.Integer, nullable=False, default=1)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    def __repr__(self):
        return f"<RollCallStatus {self.code} {self.name}>"


class RollCallRegister(db.Model):
    """The saved roll call for one class stream, one session, one date."""

    __tablename__ = "roll_call_registers"

    id = db.Column(db.Integer, primary_key=True)
    branch_id = db.Column(
        db.Integer,
        db.ForeignKey("branches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    class_id = db.Column(
        db.Integer,
        db.ForeignKey("branch_classes.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Empty string when the class has no streams, so the unique key holds.
    stream = db.Column(db.String(50), nullable=False, default="")
    session_id = db.Column(
        db.Integer,
        db.ForeignKey("roll_call_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Kept so a renamed or removed session still reads correctly later.
    session_name = db.Column(db.String(40), nullable=False)
    class_name = db.Column(db.String(80), nullable=False)
    register_date = db.Column(db.Date, nullable=False, index=True)
    locked = db.Column(db.Boolean, nullable=False, default=False)
    marked_by_id = db.Column(
        db.Integer,
        db.ForeignKey("teachers.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    session = db.relationship("RollCallSession", back_populates="registers")
    school_class = db.relationship("BranchClasses")
    marker = db.relationship("Teacher", foreign_keys=[marked_by_id])
    marks = db.relationship(
        "RollCallMark",
        back_populates="register",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        db.UniqueConstraint(
            "branch_id",
            "class_id",
            "stream",
            "session_id",
            "register_date",
            name="uq_roll_call_register",
        ),
    )

    def __repr__(self):
        return (
            f"<RollCallRegister class={self.class_id} {self.stream} "
            f"{self.register_date} session={self.session_id}>"
        )


class RollCallMark(db.Model):
    """One learner's explicit status on a saved register."""

    __tablename__ = "roll_call_marks"

    id = db.Column(db.Integer, primary_key=True)
    register_id = db.Column(
        db.Integer,
        db.ForeignKey("roll_call_registers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    student_id = db.Column(
        db.Integer,
        db.ForeignKey("students.id", ondelete="CASCADE"),
        nullable=False,
    )
    status_id = db.Column(
        db.Integer,
        db.ForeignKey("roll_call_statuses.id", ondelete="SET NULL"),
        nullable=True,
    )
    status_name = db.Column(db.String(24), nullable=False)
    counts_as_present = db.Column(db.Boolean, nullable=False, default=True)
    note = db.Column(db.String(200), nullable=True)
    marked_by_id = db.Column(
        db.Integer,
        db.ForeignKey("teachers.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    register = db.relationship("RollCallRegister", back_populates="marks")
    student = db.relationship("Student")
    status = db.relationship("RollCallStatus")
    marker = db.relationship("Teacher", foreign_keys=[marked_by_id])

    __table_args__ = (
        db.UniqueConstraint(
            "register_id",
            "student_id",
            name="uq_roll_call_mark_student",
        ),
    )

    def __repr__(self):
        return f"<RollCallMark student={self.student_id} {self.status_name}>"


class RollCallMarker(db.Model):
    """A teacher allowed to mark roll call for one class, besides its class teacher."""

    __tablename__ = "roll_call_markers"

    id = db.Column(db.Integer, primary_key=True)
    branch_id = db.Column(
        db.Integer,
        db.ForeignKey("branches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    class_id = db.Column(
        db.Integer,
        db.ForeignKey("branch_classes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    stream = db.Column(db.String(20), nullable=False, default="")
    teacher_id = db.Column(
        db.Integer,
        db.ForeignKey("teachers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = db.Column(db.DateTime, default=datetime.now)

    teacher = db.relationship(
        "Teacher",
        backref=db.backref("roll_call_assignments", lazy=True, passive_deletes=True),
    )

    __table_args__ = (
        db.UniqueConstraint(
            "branch_id",
            "class_id",
            "stream",
            "teacher_id",
            name="uq_roll_call_marker",
        ),
    )

    def __repr__(self):
        return (
            f"<RollCallMarker branch={self.branch_id} class={self.class_id} "
            f"stream={self.stream} teacher={self.teacher_id}>"
        )
