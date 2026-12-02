"""Teachers an admin allows to mark roll call for a class.

Revision ID: b3d91e6a4c20
Revises: f8c2a91d4e17
Create Date: 2026-12-02 14:05:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "b3d91e6a4c20"
down_revision = "f8c2a91d4e17"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "roll_call_markers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("branch_id", sa.Integer(), nullable=False),
        sa.Column("class_id", sa.Integer(), nullable=False),
        sa.Column("stream", sa.String(length=20), nullable=False),
        sa.Column("teacher_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["class_id"], ["branch_classes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["teacher_id"], ["teachers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "branch_id",
            "class_id",
            "stream",
            "teacher_id",
            name="uq_roll_call_marker",
        ),
    )
    op.create_index("ix_roll_call_markers_branch_id", "roll_call_markers", ["branch_id"])
    op.create_index("ix_roll_call_markers_class_id", "roll_call_markers", ["class_id"])
    op.create_index("ix_roll_call_markers_teacher_id", "roll_call_markers", ["teacher_id"])


def downgrade():
    op.drop_index("ix_roll_call_markers_teacher_id", table_name="roll_call_markers")
    op.drop_index("ix_roll_call_markers_class_id", table_name="roll_call_markers")
    op.drop_index("ix_roll_call_markers_branch_id", table_name="roll_call_markers")
    op.drop_table("roll_call_markers")
