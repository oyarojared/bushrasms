"""CBE project photos a teacher publishes for parents."""

from datetime import datetime

from . import db


class CbeProject(db.Model):
    """One published project. Photos are stored once and linked to learners."""

    __tablename__ = "cbe_projects"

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
    stream = db.Column(db.String(50), nullable=True)
    subject_id = db.Column(
        db.Integer,
        db.ForeignKey("subjects.id", ondelete="SET NULL"),
        nullable=True,
    )
    learning_area = db.Column(db.String(150), nullable=False)
    teacher_id = db.Column(
        db.Integer,
        db.ForeignKey("teachers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    term = db.Column(db.String(3), nullable=False)
    year = db.Column(db.Integer, nullable=False)
    details = db.Column(db.Text, nullable=False)
    competencies = db.Column(db.Text, nullable=False)
    comment = db.Column(db.Text, nullable=False)
    whole_class = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    branch = db.relationship("Branch")
    class_ = db.relationship("BranchClasses")
    subject = db.relationship("Subject")
    teacher = db.relationship("Teacher")
    photos = db.relationship(
        "CbeProjectPhoto",
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="CbeProjectPhoto.id",
    )
    learners = db.relationship(
        "CbeProjectLearner",
        back_populates="project",
        cascade="all, delete-orphan",
    )

    def __repr__(self):
        return f"<CbeProject {self.id} {self.learning_area}>"


class CbeProjectLearner(db.Model):
    """A learner who should see this project on the parent portal."""

    __tablename__ = "cbe_project_learners"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("cbe_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    student_id = db.Column(
        db.Integer,
        db.ForeignKey("students.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    project = db.relationship("CbeProject", back_populates="learners")
    student = db.relationship("Student")

    __table_args__ = (
        db.UniqueConstraint(
            "project_id", "student_id", name="uq_cbe_project_learner"
        ),
    )


class CbeProjectPhoto(db.Model):
    """A stored photo. The public URL uses an unguessable token, not this id."""

    __tablename__ = "cbe_project_photos"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("cbe_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token = db.Column(db.String(64), nullable=False, unique=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    project = db.relationship("CbeProject", back_populates="photos")
