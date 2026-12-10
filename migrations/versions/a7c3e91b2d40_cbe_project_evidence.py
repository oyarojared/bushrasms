"""CBE project evidence photos.

Revision ID: a7c3e91b2d40
Revises: d4e8a1c72b90
Create Date: 2026-12-10 10:50:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "a7c3e91b2d40"
down_revision = "d4e8a1c72b90"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "cbe_projects",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("branch_id", sa.Integer(), nullable=False),
        sa.Column("class_id", sa.Integer(), nullable=False),
        sa.Column("stream", sa.String(length=50), nullable=True),
        sa.Column("subject_id", sa.Integer(), nullable=True),
        sa.Column("learning_area", sa.String(length=150), nullable=False),
        sa.Column("teacher_id", sa.Integer(), nullable=True),
        sa.Column("term", sa.String(length=3), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("competencies", sa.Text(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("whole_class", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["class_id"], ["branch_classes.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["teacher_id"], ["teachers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_cbe_projects_branch_id", "cbe_projects", ["branch_id"])
    op.create_index("ix_cbe_projects_class_id", "cbe_projects", ["class_id"])
    op.create_index("ix_cbe_projects_teacher_id", "cbe_projects", ["teacher_id"])

    op.create_table(
        "cbe_project_learners",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("student_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"], ["cbe_projects.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["student_id"], ["students.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id", "student_id", name="uq_cbe_project_learner"
        ),
    )
    op.create_index(
        "ix_cbe_project_learners_project_id",
        "cbe_project_learners",
        ["project_id"],
    )
    op.create_index(
        "ix_cbe_project_learners_student_id",
        "cbe_project_learners",
        ["student_id"],
    )

    op.create_table(
        "cbe_project_photos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"], ["cbe_projects.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_cbe_project_photos_project_id", "cbe_project_photos", ["project_id"]
    )
    op.create_index(
        "ix_cbe_project_photos_token", "cbe_project_photos", ["token"], unique=True
    )


def downgrade():
    op.drop_index("ix_cbe_project_photos_token", table_name="cbe_project_photos")
    op.drop_index("ix_cbe_project_photos_project_id", table_name="cbe_project_photos")
    op.drop_table("cbe_project_photos")
    op.drop_index(
        "ix_cbe_project_learners_student_id", table_name="cbe_project_learners"
    )
    op.drop_index(
        "ix_cbe_project_learners_project_id", table_name="cbe_project_learners"
    )
    op.drop_table("cbe_project_learners")
    op.drop_index("ix_cbe_projects_teacher_id", table_name="cbe_projects")
    op.drop_index("ix_cbe_projects_class_id", table_name="cbe_projects")
    op.drop_index("ix_cbe_projects_branch_id", table_name="cbe_projects")
    op.drop_table("cbe_projects")
