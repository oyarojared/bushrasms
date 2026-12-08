from flask_login import UserMixin

from . import db


class Parent(db.Model, UserMixin):
    """A parent signs in with the phone number stored on their children."""

    __tablename__ = "parents"

    id = db.Column(db.Integer, primary_key=True)
    phone = db.Column(db.String(15), unique=True, nullable=False, index=True)
    fullname = db.Column(db.String(100), nullable=False, default="Parent")
    pin_hash = db.Column(db.String(250), nullable=False)
    created_at = db.Column(db.DateTime, server_default=db.func.now())

    children = db.relationship(
        "ParentChild",
        back_populates="parent",
        cascade="all, delete-orphan",
    )

    def get_id(self):
        return f"p:{self.id}"

    @property
    def is_parent(self):
        return True

    @property
    def is_admin(self):
        return False

    @property
    def is_super_admin(self):
        return False

    @property
    def is_system_admin(self):
        return False

    @property
    def branch_id(self):
        return None

    def __repr__(self):
        return f"<Parent {self.phone}>"


class ParentChild(db.Model):
    """One learner belongs to one parent account."""

    __tablename__ = "parent_children"

    id = db.Column(db.Integer, primary_key=True)
    parent_id = db.Column(
        db.Integer,
        db.ForeignKey("parents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    student_id = db.Column(
        db.Integer,
        db.ForeignKey("students.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )

    parent = db.relationship("Parent", back_populates="children")
    student = db.relationship("Student")

    def __repr__(self):
        return f"<ParentChild parent={self.parent_id} student={self.student_id}>"
