"""Parent accounts and a parent-only published flag on exams.

Revision ID: c8e1a4b72f90
Revises: b3d91e6a4c20
Create Date: 2026-12-08 08:50:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "c8e1a4b72f90"
down_revision = "b3d91e6a4c20"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "exams",
        sa.Column(
            "results_published",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.create_table(
        "parents",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("phone", sa.String(length=15), nullable=False),
        sa.Column("fullname", sa.String(length=100), nullable=False),
        sa.Column("pin_hash", sa.String(length=250), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("phone"),
    )
    op.create_index("ix_parents_phone", "parents", ["phone"])
    op.create_table(
        "parent_children",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=False),
        sa.Column("student_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["parent_id"], ["parents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["student_id"], ["students.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("student_id"),
    )
    op.create_index(
        "ix_parent_children_parent_id", "parent_children", ["parent_id"]
    )


def downgrade():
    op.drop_index("ix_parent_children_parent_id", table_name="parent_children")
    op.drop_table("parent_children")
    op.drop_index("ix_parents_phone", table_name="parents")
    op.drop_table("parents")
    op.drop_column("exams", "results_published")
